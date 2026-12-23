"""Peptide elemental chemistry, exact masses, and exchangeable amide counts."""

from __future__ import annotations

import re

# IUPAC 2021 monoisotopic atomic masses (Da)
ATOMIC_MASS: dict[str, float] = {
    "C": 12.0000000,
    "H": 1.00782503223,
    "N": 14.00307400443,
    "O": 15.99491461957,
    "S": 31.9720711744,
}

PROTON_MASS: float = 1.007276466621
DEUTERIUM_MASS: float = 2.01410177811
DEUTERIUM_SHIFT: float = DEUTERIUM_MASS - ATOMIC_MASS["H"]  # 1.00627674588 Da

# Neutral residue formulas (free amino acid minus H2O)
RESIDUE_FORMULAS: dict[str, dict[str, int]] = {
    "A": {"C": 3, "H": 5, "N": 1, "O": 1},
    "R": {"C": 6, "H": 12, "N": 4, "O": 1},
    "N": {"C": 4, "H": 6, "N": 2, "O": 2},
    "D": {"C": 4, "H": 5, "N": 1, "O": 3},
    "C": {"C": 3, "H": 5, "N": 1, "O": 1, "S": 1},
    "E": {"C": 5, "H": 7, "N": 1, "O": 3},
    "Q": {"C": 5, "H": 8, "N": 2, "O": 2},
    "G": {"C": 2, "H": 3, "N": 1, "O": 1},
    "H": {"C": 6, "H": 7, "N": 3, "O": 1},
    "I": {"C": 6, "H": 11, "N": 1, "O": 1},
    "L": {"C": 6, "H": 11, "N": 1, "O": 1},
    "K": {"C": 6, "H": 12, "N": 2, "O": 1},
    "M": {"C": 5, "H": 9, "N": 1, "O": 1, "S": 1},
    "F": {"C": 9, "H": 9, "N": 1, "O": 1},
    "P": {"C": 5, "H": 7, "N": 1, "O": 1},
    "S": {"C": 3, "H": 5, "N": 1, "O": 2},
    "T": {"C": 4, "H": 7, "N": 1, "O": 2},
    "W": {"C": 11, "H": 10, "N": 2, "O": 1},
    "Y": {"C": 9, "H": 9, "N": 1, "O": 2},
    "V": {"C": 5, "H": 9, "N": 1, "O": 1},
}

VALID_AMINO_ACIDS: frozenset[str] = frozenset(RESIDUE_FORMULAS.keys())

_MOD_BRACKET_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")


def clean_sequence(raw_seq: str) -> str:
    """Normalize a peptide sequence string.

    Strips flanking cleavage notation such as ``K.PEPTIDE.R`` or ``-.PEPTIDE.A``,
    removes inline bracketed modification annotations, and uppercases residues.
    """
    s = str(raw_seq).strip()
    if not s:
        raise ValueError("Empty peptide sequence")

    # Strip flanking cleavage notation like K.PEPTIDE.R
    if "." in s:
        parts = s.split(".")
        if len(parts) == 3 and len(parts[0]) <= 2 and len(parts[2]) <= 2:
            s = parts[1]
        elif len(parts) == 2 and (len(parts[0]) <= 2 or len(parts[1]) <= 2):
            s = parts[1] if len(parts[0]) <= 2 else parts[0]

    s = _MOD_BRACKET_RE.sub("", s)
    s = re.sub(r"[^A-Za-z]", "", s).upper()
    if not s:
        raise ValueError(f"No amino acid letters found in sequence: {raw_seq!r}")

    invalid = sorted(set(s) - VALID_AMINO_ACIDS)
    if invalid:
        raise ValueError(f"Unsupported amino acid code(s) {invalid} in sequence {s!r}")
    return s


def peptide_formula(sequence: str, charge: int = 0) -> dict[str, int]:
    """Return exact elemental composition of a peptide (including terminal H2O + z H+)."""
    seq = clean_sequence(sequence)
    if charge < 0:
        raise ValueError(f"Charge must be non-negative, got {charge}")

    counts: dict[str, int] = {"C": 0, "H": 2 + charge, "N": 0, "O": 1, "S": 0}
    for aa in seq:
        for elem, n in RESIDUE_FORMULAS[aa].items():
            counts[elem] += n
    return counts


def neutral_monoisotopic_mass(sequence: str) -> float:
    """Return neutral monoisotopic mass (Da) of a peptide."""
    formula = peptide_formula(sequence, charge=0)
    return sum(ATOMIC_MASS[elem] * n for elem, n in formula.items())


def monoisotopic_mz(sequence: str, charge: int) -> float:
    """Return exact [M + zH]^z+ monoisotopic m/z."""
    if charge <= 0:
        raise ValueError(f"Ion charge must be positive, got {charge}")
    return (neutral_monoisotopic_mass(sequence) + charge * PROTON_MASS) / charge


def max_exchangeable_amides(sequence: str, nterm_fast_exchange: int = 2) -> int:
    """Count slow-exchanging backbone amide hydrogens.

    Excludes the first ``nterm_fast_exchange`` residues (default 2: N-terminus + residue 2)
    and any Proline residues after those initial residues.
    """
    seq = clean_sequence(sequence)
    if nterm_fast_exchange < 0:
        raise ValueError("nterm_fast_exchange must be >= 0")
    if len(seq) <= nterm_fast_exchange:
        return 0
    tail = seq[nterm_fast_exchange:]
    prolines = tail.count("P")
    return max(0, len(tail) - prolines)


def isotope_channel_mzs(
    mono_mz: float,
    charge: int,
    n_channels: int,
    use_deuterium_spacing: bool = True,
) -> list[float]:
    """Return expected m/z values for isotope channels k = 0 .. n_channels-1."""
    # For natural 13C spacing vs deuterium spacing:
    # 13C - 12C = 1.003354835 Da; 2H - 1H = 1.006276746 Da.
    # For deuterated envelopes, deuterium shift dominates; for pure 0s natural envelopes,
    # 13C spacing is exact.
    spacing = DEUTERIUM_SHIFT if use_deuterium_spacing else 1.00335483507
    step = spacing / charge
    return [mono_mz + k * step for k in range(n_channels)]
