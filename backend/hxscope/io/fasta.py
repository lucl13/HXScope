"""FASTA parser and residue coordinate locator."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class FastaEntry:
    header: str
    name: str
    sequence: str


def parse_fasta(path: str | Path) -> list[FastaEntry]:
    """Parse one or more protein records from a FASTA file."""
    entries: list[FastaEntry] = []
    header: Optional[str] = None
    chunks: list[str] = []

    with open(path, "r", encoding="utf-8-sig") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                if header is not None:
                    entries.append(
                        FastaEntry(
                            header=header,
                            name=header.split()[0],
                            sequence="".join(chunks).upper(),
                        )
                    )
                header = line[1:].strip()
                chunks = []
            else:
                chunks.append(line.replace(" ", ""))

    if header is not None:
        entries.append(
            FastaEntry(
                header=header,
                name=header.split()[0],
                sequence="".join(chunks).upper(),
            )
        )
    elif chunks:
        # Raw sequence without FASTA header
        entries.append(
            FastaEntry(
                header="protein",
                name="protein",
                sequence="".join(chunks).upper(),
            )
        )
    return entries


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
