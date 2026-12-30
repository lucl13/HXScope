"""Intrinsic backbone amide H/D exchange rates and local unfolding free energy (dG).

Implements the standard random-coil intrinsic rate model from:
- Bai, Milne, Mayne & Englander, Proteins 17, 75-86 (1993)
- Connelly, Bai, Jeng & Englander, Proteins 17, 87-92 (1993)
- Mori, van Zijl & Shortle, Proteins 28, 325-332 (1997)
- Nguyen, Mayne, Phillips & Englander, J. Am. Soc. Mass Spectrom. 29, 1936-1939 (2018)
"""

from __future__ import annotations

import math
from typing import Optional, Sequence

_R_CAL_MOL_K = 1.987
_R_J_MOL_K = 8.3145
_T_REF_CAT_K = 293.0
_T_REF_PKA_K = 278.0

# Poly-DL-alanine HD reference catalytic rates (s^-1; log10(min^-1) converted via /60)
_K_ACID_REF = (10.0**1.62) / 60.0
_K_BASE_REF = (10.0**10.18) / 60.0
_K_WATER_REF = (10.0**-1.50) / 60.0

# Activation energies (cal/mol)
_EA_ACID = 14000.0
_EA_BASE = 17000.0
_EA_WATER = 19000.0
_EA_IONIZABLE = {"D": 1000.0, "E": 1083.0, "H": 7500.0}
_PKA_REF_HD = {"D": 4.48, "E": 4.93, "H": 7.42}
_PKD_WATER = 15.05

# Inductive side-chain log10 modifiers: (acid_left, acid_right, base_left, base_right)
_SIDECHAIN_PARAMS: dict[str, tuple[float, float, float, float]] = {
    "A": (0.00, 0.00, 0.00, 0.00),
    "C": (-0.54, -0.46, 0.62, 0.55),
    "D0": (0.90, 0.58, 0.10, -0.18),
    "D+": (-0.90, -0.12, 0.69, 0.60),
    "E0": (-0.90, 0.31, -0.11, -0.15),
    "E+": (-0.60, -0.27, 0.24, 0.39),
    "F": (-0.52, -0.43, -0.24, 0.06),
    "G": (-0.22, 0.22, -0.03, 0.17),
    "H0": (0.00, 0.00, -0.10, 0.14),
    "H+": (-0.80, -0.51, 0.80, 0.83),
    "I": (-0.91, -0.59, -0.73, -0.23),
    "K": (-0.56, -0.29, -0.04, 0.12),
    "L": (-0.57, -0.13, -0.58, -0.21),
    "M": (-0.64, -0.28, -0.01, 0.11),
    "N": (-0.58, -0.13, 0.49, 0.32),
    "P": (math.nan, -0.19, math.nan, -0.24),
    "Q": (-0.47, -0.27, 0.06, 0.20),
    "R": (-0.59, -0.32, 0.08, 0.22),
    "S": (-0.44, -0.39, 0.37, 0.30),
    "T": (-0.79, -0.47, -0.07, 0.20),
    "V": (-0.74, -0.30, -0.70, -0.14),
    "W": (-0.40, -0.44, -0.41, -0.11),
    "Y": (-0.41, -0.37, -0.27, 0.05),
}
_NTERM_ACID_RIGHT = -1.32
_NTERM_BASE_RIGHT = 1.62
_CTERM_BASE_LEFT = -1.80


def _mix_ionizable(prot: float, deprot: float, pd: float, pka: float) -> float:
    num = 10.0 ** (prot - pd) + 10.0 ** (deprot - pka)
    den = 10.0**-pka + 10.0**-pd
    return math.log10(num / den)


def intrinsic_exchange_rates(
    sequence: str,
    temperature_k: float = 293.15,
    ph_read: float = 7.0,
    d2o_saturation: float = 1.0,
) -> list[Optional[float]]:
    """Compute intrinsic H->D amide exchange rates k_int (s^-1) per residue.

    Returns ``None`` for the N-terminal residue (index 0), prolines, and unknown residues.
    """
    seq = "".join(ch for ch in (sequence or "").upper() if ch.isalpha())
    n = len(seq)
    if n == 0:
        return []

    sat = max(0.0, min(1.0, float(d2o_saturation)))
    pd = float(ph_read) + 0.4 * sat
    conc_d = 10.0**-pd
    conc_od = 10.0 ** (pd - _PKD_WATER)

    inv_dt_cat = (1.0 / float(temperature_k)) - (1.0 / _T_REF_CAT_K)
    k_acid = _K_ACID_REF * math.exp(-_EA_ACID * inv_dt_cat / _R_CAL_MOL_K)
    k_base = _K_BASE_REF * math.exp(-_EA_BASE * inv_dt_cat / _R_CAL_MOL_K)
    k_water = _K_WATER_REF * math.exp(-_EA_WATER * inv_dt_cat / _R_CAL_MOL_K)

    inv_dt_pka = (1.0 / float(temperature_k)) - (1.0 / _T_REF_PKA_K)
    params = dict(_SIDECHAIN_PARAMS)
    pka_e = _PKA_REF_HD["E"]
    for aa in ("D", "E", "H"):
        pka = -math.log10(
            (10.0 ** -_PKA_REF_HD[aa])
            * math.exp(-_EA_IONIZABLE[aa] * inv_dt_pka / _R_CAL_MOL_K)
        )
        if aa == "E":
            pka_e = pka
        p0 = _SIDECHAIN_PARAMS[aa + "0"]
        pp = _SIDECHAIN_PARAMS[aa + "+"]
        params[aa] = tuple(
            _mix_ionizable(pp[k], p0[k], pd, pka) for k in range(4)
        )  # type: ignore[assignment]

    cterm_acid_left = _mix_ionizable(0.05, 0.96, pd, pka_e)

    rates: list[Optional[float]] = []
    for i, aa in enumerate(seq):
        if i == 0 or aa == "P":
            rates.append(None)
            continue
        prev_aa = seq[i - 1]
        if aa not in params or prev_aa not in params:
            rates.append(None)
            continue
        prev_p = params[prev_aa]
        curr_p = params[aa]
        acid_exp = prev_p[1] + curr_p[0]
        base_exp = prev_p[3] + curr_p[2]
        if i == 1:
            acid_exp += _NTERM_ACID_RIGHT
            base_exp += _NTERM_BASE_RIGHT
        if i == n - 1:
            acid_exp += cterm_acid_left
            base_exp += _CTERM_BASE_LEFT
        fa = 10.0**acid_exp
        fb = 10.0**base_exp
        k_tot = fa * k_acid * conc_d + fb * k_base * conc_od + fb * k_water
        rates.append(k_tot if math.isfinite(k_tot) and k_tot > 0.0 else None)
    return rates


def compute_pfnet_dg_kj_mol(
    sequence: str,
    log_kex: Sequence[Optional[float]],
    temperature_k: float = 293.15,
    ph_read: float = 7.0,
    d2o_saturation: float = 1.0,
) -> tuple[list[Optional[float]], list[Optional[float]]]:
    """Compute per-residue local unfolding free energy dG (kJ/mol) and log10(PF).

    Uses ``log10(PF) = log10(k_int) - log10(k_ex)`` and
    ``dG = R * T * ln(10) * log10(PF) / 1000`` (kJ/mol), matching PFNet / EX2 biophysics.
    """
    rates = intrinsic_exchange_rates(
        sequence=sequence,
        temperature_k=temperature_k,
        ph_read=ph_read,
        d2o_saturation=d2o_saturation,
    )
    rt_ln10_kj = _R_J_MOL_K * float(temperature_k) * math.log(10.0) / 1000.0
    n = max(len(rates), len(log_kex))
    dg_list: list[Optional[float]] = []
    log_pf_list: list[Optional[float]] = []
    for i in range(n):
        k_int = rates[i] if i < len(rates) else None
        lk = log_kex[i] if i < len(log_kex) else None
        if (
            k_int is None
            or lk is None
            or not math.isfinite(k_int)
            or k_int <= 0.0
            or not math.isfinite(float(lk))
            or float(lk) <= -50.0
        ):
            dg_list.append(None)
            log_pf_list.append(None)
            continue
        log_pf = math.log10(k_int) - float(lk)
        dg = rt_ln10_kj * log_pf
        log_pf_list.append(round(log_pf, 4))
        dg_list.append(round(dg, 3))
    return dg_list, log_pf_list
