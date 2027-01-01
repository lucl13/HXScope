"""Reference RT evidence across raw extraction, cached refits and manual edits."""

from dataclasses import replace

import pytest

from hxscope.io.fasta import FastaEntry
from hxscope.io.peptide_list import PeptideColumnMapping
from hxscope.pipeline import (
    InputFileEntry,
    append_peptides_to_project,
    build_project,
    recalculate_project,
)
from hxscope.storage.project_db import ProjectDB
from tests.synthetic_ms import SyntheticPeptideSignal, write_synthetic_mzxml


def _write_reference(path, trigger=3.0):
    return write_synthetic_mzxml(path, [
        SyntheticPeptideSignal("VHVDGVTYT", 2, 3.0, 0.12, 1e5, 0.0, include_ms2=trigger == 3.0),
        SyntheticPeptideSignal("VHVDGVTYT", 2, 5.2, 0.12, 1e6, 0.0, include_ms2=trigger == 5.2),
        SyntheticPeptideSignal("FADEMAKR", 2, 8.0, 0.12, 1e5, 0.0),
    ], is_reference=True)


def _project(tmp_path, row="VHVDGVTYT,2,", trigger=3.0):
    raw = _write_reference(tmp_path / "ref.mzXML", trigger)
    csv = tmp_path / "pool.csv"
    csv.write_text(f"Sequence,Charge,RT\n{row}\n")
    proj = tmp_path / "trial.hdxproj"
    build_project(
        proj, "Trial", csv, PeptideColumnMapping(sequence="Sequence", charge="Charge", rt="RT"),
        [InputFileEntry(str(raw), role="reference")],
        protein=FastaEntry(name="Test", header="Test", sequence="GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKR"),
    )
    return proj, raw


def _ref(proj, pid=1):
    with ProjectDB(proj) as db:
        return db.get_measurement(pid, 1)


def test_cached_ms2_anchor_rejects_stronger_peak_and_refreshes_on_reextraction(tmp_path):
    proj, raw = _project(tmp_path)
    original = _ref(proj)
    assert original.apex_rt_min == pytest.approx(3.0, abs=0.05)
    assert original.expected_rt_min != original.apex_rt_min
    assert original.status_note == "OK (ms2_trigger)"
    raw.unlink()
    for _ in range(2):
        recalculate_project(proj)
        assert _ref(proj) == original

    _write_reference(raw, trigger=5.2)
    recalculate_project(proj, reextract_raw=True)
    updated = _ref(proj)
    assert updated.apex_rt_min == pytest.approx(5.2, abs=0.05)
    assert updated.expected_rt_min != original.expected_rt_min
    recalculate_project(proj)
    assert _ref(proj) == updated


def test_cached_anchor_uses_legacy_automatic_result_independent_of_manual_edit(tmp_path):
    proj, raw = _project(tmp_path)
    original = _ref(proj)
    manual = replace(original, expected_rt_min=5.2, apex_rt_min=5.2, rt_start_min=5.1, rt_end_min=5.3)
    with ProjectDB(proj) as db:
        db.save_auto_measurements([replace(original, status_note="OK")])
        db.apply_manual_override(manual)
    raw.unlink()
    recalculate_project(proj, preserve_manual=True)
    assert _ref(proj) == manual
    recalculate_project(proj, preserve_manual=False)
    assert _ref(proj) == original


def test_legacy_manual_payload_retains_rt_without_claiming_ms2_provenance(tmp_path):
    proj, raw = _project(tmp_path)
    original = _ref(proj)
    with ProjectDB(proj) as db:
        db.save_auto_measurements([replace(original, is_manual=True, status_note="OK")])
    raw.unlink()
    for _ in range(2):
        recalculate_project(proj)
        assert _ref(proj) == replace(original, status_note="OK (cached_rt)")


@pytest.mark.parametrize("rt,trigger", [("5.2", 3.0), ("", None)])
def test_cached_reference_honors_input_rt_and_missing_trigger(tmp_path, rt, trigger):
    proj, raw = _project(tmp_path, row=f"VHVDGVTYT,2,{rt}", trigger=trigger)
    original = _ref(proj)
    assert original.apex_rt_min == pytest.approx(5.2, abs=0.05)
    assert original.expected_rt_min == (5.2 if rt else None)
    raw.unlink()
    result = recalculate_project(proj)
    assert result["unanchored_cached_references"] == (0 if rt else 1)
    assert _ref(proj) == original


def test_appended_reference_anchor_survives_initially_bounded_import(tmp_path):
    proj, raw = _project(tmp_path, row="FADEMAKR,2,8.0")
    with ProjectDB(proj) as db:
        assert db.list_files()[0].ms2_count == 0
    append_peptides_to_project(proj, sequences_text="VHVDGVTYT, 2")
    appended = _ref(proj, 2)
    assert appended.apex_rt_min == pytest.approx(3.0, abs=0.05)
    raw.unlink()
    recalculate_project(proj)
    assert _ref(proj, 2) == appended


@pytest.mark.parametrize("manual", [False, True])
def test_reclassified_sample_rt_is_not_ms2_evidence(tmp_path, manual):
    proj, raw = _project(tmp_path, trigger=None)
    original = _ref(proj)
    with ProjectDB(proj) as db:
        ref = db.list_files()[0]
        db.save_file(replace(ref, role="deuterated", ms2_count=1))
        db.save_auto_measurements([replace(original, expected_rt_min=3.0)])
        locked = replace(original, expected_rt_min=4.0)
        if manual:
            db.apply_manual_override(locked)
            db.save_file(ref)
        else:
            db.update_file_metadata(
                1, role="reference", state="Apo", timepoint_sec=0.0,
                replicate=1, reference_group="default",
            )
        assert not db.reference_anchors(1)
        assert db.get_measurement(1, 1) == (locked if manual else original)

    raw.unlink()
    recalculate_project(proj)
    assert _ref(proj) == (locked if manual else original)
