"""Lightweight PDB/mmCIF parsing, sequence alignment, and remote fetching for 3D structure viewing."""

from __future__ import annotations

import json
import os
import re
import shlex
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal, Optional

MAX_STRUCTURE_BYTES = 25 * 1024 * 1024  # 25 MB safety limit
_VALID_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,16}$")

_AA3_TO_1: dict[str, str] = {
    "ALA": "A",
    "ARG": "R",
    "ASN": "N",
    "ASP": "D",
    "CYS": "C",
    "CYX": "C",
    "CYM": "C",
    "GLN": "Q",
    "GLU": "E",
    "GLY": "G",
    "HIS": "H",
    "HID": "H",
    "HIE": "H",
    "HIP": "H",
    "ILE": "I",
    "LEU": "L",
    "LYS": "K",
    "MET": "M",
    "MSE": "M",
    "PHE": "F",
    "PRO": "P",
    "SER": "S",
    "SEP": "S",
    "THR": "T",
    "TPO": "T",
    "TRP": "W",
    "TYR": "Y",
    "PTR": "Y",
    "VAL": "V",
    "SEC": "U",
    "PYL": "O",
}


def detect_structure_format(filename: str, content: str) -> Literal["pdb", "cif"]:
    """Detect whether structure text is PDB or mmCIF."""
    lower = (filename or "").strip().lower()
    if lower.endswith((".cif", ".mmcif")):
        return "cif"
    if lower.endswith((".pdb", ".ent")):
        return "pdb"
    head = content[:8192]
    if "_atom_site." in head or re.search(r"(?m)^data_\S+", head):
        return "cif"
    if re.search(r"(?m)^(ATOM  |HETATM|HEADER|MODEL )", head):
        return "pdb"
    raise ValueError("Unrecognized structure format. Upload a .pdb or .cif (mmCIF) file.")


def _parse_pdb_chains(content: str) -> dict[str, list[tuple[int, str]]]:
    """Extract ordered (resseq, aa1) residue lists per chain from PDB ATOM/HETATM records."""
    chains: dict[str, list[tuple[int, str]]] = {}
    seen: dict[str, set[int]] = {}
    in_first_model = True
    saw_model = False

    for line in content.splitlines():
        rec = line[:6]
        if rec == "MODEL ":
            if saw_model:
                in_first_model = False
                break
            saw_model = True
            continue
        if rec == "ENDMDL":
            if saw_model:
                break
            continue
        if rec not in ("ATOM  ", "HETATM") or len(line) < 27:
            continue
        resname = line[17:20].strip().upper()
        aa1 = _AA3_TO_1.get(resname)
        if aa1 is None:
            continue
        atom_name = line[12:16].strip()
        # Prefer CA atoms, but accept N/C/O backbone if CA is absent (handled via seen set)
        if atom_name not in ("CA", "N", "C"):
            continue
        chain_id = line[21].strip() or "A"
        try:
            resseq = int(line[22:26].strip())
        except ValueError:
            continue
        chain_seen = seen.setdefault(chain_id, set())
        if resseq in chain_seen:
            continue
        chain_seen.add(resseq)
        chains.setdefault(chain_id, []).append((resseq, aa1))

    return chains


def _tokenize_cif_line(line: str) -> list[str]:
    """Split a single mmCIF data line respecting single/double quotes."""
    if "'" not in line and '"' not in line:
        return line.split()
    try:
        return shlex.split(line, posix=True)
    except ValueError:
        return line.split()


def _parse_cif_chains(content: str) -> dict[str, list[tuple[int, str]]]:
    """Extract ordered (auth_seq_id, aa1) residue lists per chain from mmCIF _atom_site."""
    lines = content.splitlines()
    n = len(lines)
    i = 0
    chains: dict[str, list[tuple[int, str]]] = {}
    seen: dict[str, set[int]] = {}

    while i < n:
        stripped = lines[i].strip()
        if stripped != "loop_":
            i += 1
            continue
        i += 1
        cols: list[str] = []
        while i < n and lines[i].lstrip().startswith("_"):
            cols.append(lines[i].strip().split()[0])
            i += 1
        if not cols or not cols[0].startswith("_atom_site."):
            continue

        col_idx = {name: idx for idx, name in enumerate(cols)}
        idx_comp = col_idx.get("_atom_site.label_comp_id", col_idx.get("_atom_site.auth_comp_id", -1))
        idx_atom = col_idx.get("_atom_site.label_atom_id", col_idx.get("_atom_site.auth_atom_id", -1))
        idx_auth_chain = col_idx.get("_atom_site.auth_asym_id", -1)
        idx_label_chain = col_idx.get("_atom_site.label_asym_id", -1)
        idx_auth_seq = col_idx.get("_atom_site.auth_seq_id", -1)
        idx_label_seq = col_idx.get("_atom_site.label_seq_id", -1)
        idx_model = col_idx.get("_atom_site.pdbx_PDB_model_num", -1)
        if idx_comp < 0 or (idx_auth_seq < 0 and idx_label_seq < 0):
            break

        first_model: Optional[str] = None
        ncols = len(cols)

        while i < n:
            raw = lines[i].strip()
            if not raw or raw.startswith("#"):
                i += 1
                continue
            if raw.startswith(("loop_", "data_", "_")) or raw.startswith(";"):
                break
            tokens = _tokenize_cif_line(raw)
            i += 1
            if len(tokens) < ncols:
                continue
            if idx_model >= 0:
                mnum = tokens[idx_model]
                if first_model is None:
                    first_model = mnum
                elif mnum != first_model:
                    continue
            if idx_atom >= 0 and tokens[idx_atom] not in ("CA", "N", "C"):
                continue
            aa1 = _AA3_TO_1.get(tokens[idx_comp].upper())
            if aa1 is None:
                continue
            chain_id = ""
            if idx_auth_chain >= 0 and tokens[idx_auth_chain] not in (".", "?"):
                chain_id = tokens[idx_auth_chain]
            elif idx_label_chain >= 0 and tokens[idx_label_chain] not in (".", "?"):
                chain_id = tokens[idx_label_chain]
            chain_id = chain_id or "A"

            seq_tok = ""
            if idx_auth_seq >= 0 and tokens[idx_auth_seq] not in (".", "?"):
                seq_tok = tokens[idx_auth_seq]
            elif idx_label_seq >= 0 and tokens[idx_label_seq] not in (".", "?"):
                seq_tok = tokens[idx_label_seq]
            try:
                resseq = int(seq_tok)
            except ValueError:
                continue

            chain_seen = seen.setdefault(chain_id, set())
            if resseq in chain_seen:
                continue
            chain_seen.add(resseq)
            chains.setdefault(chain_id, []).append((resseq, aa1))
        break

    return chains


def parse_structure_chains(
    content: str, fmt: Literal["pdb", "cif"]
) -> dict[str, list[tuple[int, str]]]:
    """Parse chains and ordered protein residues from PDB or mmCIF text."""
    chains = _parse_cif_chains(content) if fmt == "cif" else _parse_pdb_chains(content)
    if not chains:
        raise ValueError(
            "No protein residues found in structure file. Ensure it contains ATOM records."
        )
    return chains


def _best_offset_for_chain(
    residues: list[tuple[int, str]], protein_sequence: str
) -> tuple[int, float]:
    """Find integer offset (project_res = struct_res + offset) maximizing exact AA match."""
    seq = re.sub(r"[^A-Za-z]", "", protein_sequence or "").upper()
    if not seq or not residues:
        return 0, 0.0

    positions_by_aa: dict[str, list[int]] = {}
    for idx0, aa in enumerate(seq):
        positions_by_aa.setdefault(aa, []).append(idx0 + 1)

    votes: dict[int, int] = {}
    for struct_res, aa in residues:
        for proj_res in positions_by_aa.get(aa, ()):
            off = proj_res - struct_res
            votes[off] = votes.get(off, 0) + 1

    if not votes:
        return 0, 0.0

    best_offset, best_matches = max(
        votes.items(),
        key=lambda kv: (kv[1], -abs(kv[0]), -kv[0]),
    )
    denom = max(1, min(len(residues), len(seq)))
    return int(best_offset), round(float(best_matches) / float(denom), 4)


def analyze_structure_metadata(
    content: str,
    fmt: Literal["pdb", "cif"],
    name: str,
    source: str,
    protein_sequence: str = "",
) -> dict:
    """Parse chains, suggest best chain & residue offset against protein_sequence."""
    chains_map = parse_structure_chains(content, fmt)
    chain_entries: list[dict] = []

    for cid, res_list in chains_map.items():
        res_nums = [r[0] for r in res_list]
        off, match_frac = _best_offset_for_chain(res_list, protein_sequence)
        chain_entries.append(
            {
                "id": cid,
                "residue_count": len(res_list),
                "res_min": min(res_nums),
                "res_max": max(res_nums),
                "suggested_offset": off,
                "match_fraction": match_frac,
            }
        )

    best = max(
        chain_entries,
        key=lambda c: (
            c["match_fraction"],
            c["residue_count"],
            -abs(c["suggested_offset"]),
        ),
    )

    return {
        "name": name,
        "filename": f"structure_model.{fmt}",
        "format": fmt,
        "source": source,
        "chain": best["id"],
        "residue_offset": int(best["suggested_offset"]),
        "match_fraction": float(best["match_fraction"]),
        "chains": chain_entries,
    }


def _download_bytes(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "HXScope/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_STRUCTURE_BYTES + 1)
    if len(data) > MAX_STRUCTURE_BYTES:
        raise ValueError("Remote structure exceeds 25 MB limit.")
    return data


def fetch_remote_structure(
    source: Literal["rcsb", "alphafold"], identifier: str
) -> tuple[str, Literal["pdb", "cif"], str, str]:
    """Fetch a structure from RCSB PDB or AlphaFold DB.

    Returns (content, format, display_name, source_tag).
    """
    ident = (identifier or "").strip().upper()
    if not _VALID_ID_RE.match(ident):
        raise ValueError(
            "Invalid structure identifier. Use a 4-character PDB ID (e.g. 1UBQ) "
            "or a UniProt accession (e.g. P0CG48)."
        )

    if source == "rcsb":
        urls: list[tuple[str, Literal["cif", "pdb"]]] = [
            (f"https://files.rcsb.org/download/{ident}.cif", "cif"),
            (f"https://files.rcsb.org/download/{ident}.pdb", "pdb"),
        ]
        last_err: Optional[Exception] = None
        for url, fmt in urls:
            try:
                raw = _download_bytes(url)
                text = raw.decode("utf-8", errors="replace")
                return text, fmt, ident, f"rcsb:{ident}"
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code == 404:
                    continue
                raise RuntimeError(f"RCSB download failed (HTTP {exc.code}).") from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Network error contacting RCSB PDB: {exc.reason}") from exc
        raise FileNotFoundError(f"PDB entry '{ident}' was not found on RCSB PDB.") from last_err

    if source == "alphafold":
        meta_url = f"https://alphafold.ebi.ac.uk/api/prediction/{ident}"
        try:
            meta_bytes = _download_bytes(meta_url)
            entries = json.loads(meta_bytes.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(
                    f"AlphaFold model for UniProt '{ident}' was not found."
                ) from exc
            raise RuntimeError(f"AlphaFold DB API error (HTTP {exc.code}).") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Network error contacting AlphaFold DB: {exc.reason}") from exc

        if not isinstance(entries, list) or not entries:
            raise FileNotFoundError(f"No AlphaFold prediction found for UniProt '{ident}'.")
        entry = entries[0]
        model_url = entry.get("cifUrl") or entry.get("pdbUrl")
        fmt: Literal["cif", "pdb"] = "cif" if entry.get("cifUrl") else "pdb"
        if not model_url:
            raise RuntimeError(f"AlphaFold metadata for '{ident}' contained no structure URL.")
        try:
            raw = _download_bytes(str(model_url))
            text = raw.decode("utf-8", errors="replace")
        except (urllib.error.HTTPError, urllib.error.URLError) as exc:
            raise RuntimeError(f"Failed to download AlphaFold structure: {exc}") from exc
        entry_id = str(entry.get("entryId") or f"AF-{ident}")
        return text, fmt, entry_id, f"alphafold:{ident}"

    raise ValueError(f"Unsupported remote structure source: {source}")


def write_project_structure_file(
    project_dir: Path, fmt: Literal["pdb", "cif"], content: str
) -> Path:
    """Atomically write structure_model.<fmt> inside .hdxproj and remove alternate format."""
    target = project_dir / f"structure_model.{fmt}"
    other = project_dir / ("structure_model.pdb" if fmt == "cif" else "structure_model.cif")
    tmp = project_dir / f".structure_model.{fmt}.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)
    if other.exists():
        try:
            other.unlink()
        except OSError:
            pass
    return target


def remove_project_structure_files(project_dir: Path) -> None:
    """Remove any stored structure model files in .hdxproj."""
    for name in ("structure_model.cif", "structure_model.pdb"):
        p = project_dir / name
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
