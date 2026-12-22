"""Unit tests for peptide chemistry and exact natural isotopic distributions."""

from __future__ import annotations

import numpy as np
import pytest

from open_hde.core.chemistry import (
    clean_sequence,
    max_exchangeable_amides,
    monoisotopic_mz,
    neutral_monoisotopic_mass,
    peptide_formula,
)
from open_hde.core.isotopes import natural_isotope_distribution, theoretical_natural_centroid_mz


def test_clean_sequence_handles_flanks_and_mods():
    assert clean_sequence("K.VHVDGVTYT.F") == "VHVDGVTYT"
    assert clean_sequence("  tytfsnpeeakk  ") == "TYTFSNPEEAKK"
    assert clean_sequence("M[+15.995]AK(ox)") == "MAK"
    with pytest.raises(ValueError):
        clean_sequence("PEPTIDEZ")


def test_peptide_formula_and_mass():
    # Single Glycine: C2 H5 N1 O2 -> neutral monoisotopic mass 75.0320284 Da
    assert peptide_formula("G", charge=0) == {"C": 2, "H": 5, "N": 1, "O": 2, "S": 0}
    assert neutral_monoisotopic_mass("G") == pytest.approx(75.0320284, abs=1e-5)

    # [M + 2H]2+ for PEPTIDE
    m_neutral = neutral_monoisotopic_mass("PEPTIDE")
    mz2 = monoisotopic_mz("PEPTIDE", charge=2)
    assert mz2 == pytest.approx((m_neutral + 2 * 1.007276466621) / 2.0, abs=1e-6)


def test_max_exchangeable_amides():
    # "PEPTIDE" (len 7): first 2 residues ("PE") excluded; remaining "PTIDE" has 1 Pro -> 4 exchangeable
    assert max_exchangeable_amides("PEPTIDE", nterm_fast_exchange=2) == 4
    # If nterm_fast_exchange=1: remaining "EPTIDE" has 1 Pro -> 5 exchangeable
    assert max_exchangeable_amides("PEPTIDE", nterm_fast_exchange=1) == 5
    # Short peptide
    assert max_exchangeable_amides("GA", nterm_fast_exchange=2) == 0


def test_natural_isotope_distribution_properties():
    p0 = natural_isotope_distribution("VHVDGVTYT", charge=2)
    assert p0.sum() == pytest.approx(1.0, abs=1e-9)
    assert np.all(p0 >= 0.0)
    # For a ~1 kDa peptide (~45 carbons), M0 > M1 > M2
    assert p0[0] > p0[1] > p0[2]
    # Natural centroid should be slightly higher than monoisotopic m/z
    mono = monoisotopic_mz("VHVDGVTYT", charge=2)
    cent = theoretical_natural_centroid_mz("VHVDGVTYT", charge=2)
    assert cent > mono
    assert cent - mono < 0.6
