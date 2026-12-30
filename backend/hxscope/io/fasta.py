"""FASTA parser and residue coordinate locator."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


@dataclass
class FastaEntry:
    header: str
    name: str
    sequence: str


def parse_fasta(path: str | Path) -> list[FastaEntry]:
    """Parse one or more protein records from a FASTA file."""
    with open(path, encoding="utf-8-sig") as fh:
        return _parse_records(fh)


def _parse_records(lines: Iterable[str]) -> list[FastaEntry]:
    entries: list[FastaEntry] = []
    header = None
    chunks: list[str] = []

    def finish_record() -> None:
        title = header or "protein"
        entries.append(FastaEntry(title, title.split()[0], "".join(chunks).upper()))

    for line in lines:
        line = line.strip()
        if line.startswith(">"):
            if header is not None:
                finish_record()
            header = line[1:].strip()
            chunks = []
        elif line:
            chunks.extend(line.split())
    if chunks or header is not None:
        finish_record()
    return entries


def project_protein(
    fasta_path: str | Path | None = None, protein_sequence: str | None = None
) -> FastaEntry:
    path = str(fasta_path).strip() if fasta_path else ""
    text = (protein_sequence or "").strip()
    if path and text:
        raise ValueError("Provide either a FASTA file or a full protein sequence, not both.")
    if path:
        source = Path(path).expanduser()
        if not source.is_file():
            raise FileNotFoundError(f"FASTA file not found: {source}")
        entries = parse_fasta(source)
    else:
        entries = _parse_records(text.splitlines())
        if len(entries) > 1:
            raise ValueError("Paste one full protein sequence.")
    if not entries or not entries[0].sequence:
        raise ValueError("A full protein sequence is required. Provide a FASTA file or sequence.")
    protein = entries[0]
    if not re.fullmatch(r"[A-Z]+\*?", protein.sequence):
        raise ValueError("Use single-letter amino acid codes for the full protein sequence.")
    protein.sequence = protein.sequence.removesuffix("*")
    return protein


def locate_peptide_in_protein(
    peptide_seq: str, protein_seq: str
) -> list[tuple[int, int]]:
    """Find all 1-indexed inclusive (start, end) coordinates of peptide_seq in protein_seq."""
    matches: list[tuple[int, int]] = []
    start = 0
    p_len = len(peptide_seq)
    while True:
        idx = protein_seq.find(peptide_seq, start)
        if idx == -1:
            break
        matches.append((idx + 1, idx + p_len))
        start = idx + 1
    return matches
