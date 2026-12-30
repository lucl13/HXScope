"""Synthetic Apo/Bound showcase, processed by the normal HXScope pipeline."""
from pathlib import Path
import math
import tempfile

from hxscope.demo import _DemoSignal, _write_demo_mzxml
from hxscope.io.peptide_list import PeptideColumnMapping
from hxscope.models import AnalysisConfig
from hxscope.pipeline import InputFileEntry, build_project

LABELING_TIMES = (1, 3, 10, 30, 100, 300, 1000, 3000, 10000)


def create_comparison_demo(output_dir):
    """Generate narrow Gaussian XICs and slower exchange for the bound state.

    A saturating exchange process is sigmoidal on a logarithmic time axis.
    These are synthetic acquisition inputs, not a fit or changes to measured outputs.
    """
    peptides = [
        ('GSHMTQVHVDGV', 1, 12, 2, 3.20, 70),
        ('VHVDGVTYT', 7, 15, 2, 4.10, 95),
        ('TYTFSNPEEAKK', 13, 24, 2, 5.10, 110),
        ('NPEEAKKFADEM', 18, 29, 2, 6.00, 130),
        ('KFADEMAKGTW', 24, 34, 2, 6.85, 60),
        ('GTWEIKLNVTKQA', 35, 47, 3, 7.65, 150),
    ]
    with tempfile.TemporaryDirectory(prefix='hxscope_comparison_') as directory:
        root = Path(directory)
        fasta = root / 'protein.fasta'
        fasta.write_text('>Demo_Protein\nGSHMTQVHVDGVTYTFSNPEEAKKFADEMAKGTWGTWEIKLNVTKQA\n')
        table = root / 'peptides.csv'
        table.write_text('Sequence,Start,End,Charge,RT_min\n' + '\n'.join(
            f'{seq},{start},{end},{charge},{rt}' for seq,start,end,charge,rt,_ in peptides
        ) + '\n')
        files = []
        for state, protection in [('Apo', 1.0), ('Bound', 5.0)]:
            acquisitions = [('reference', 0), *[('deuterated', t) for t in LABELING_TIMES], ('fully_deuterated', -1)]
            for role, time in acquisitions:
                signals = []
                for seq, _, _, charge, rt, tau in peptides:
                    if role == 'reference':
                        fraction = 0.0
                    elif role == 'fully_deuterated':
                        fraction = 0.88
                    else:
                        # Realistic bi-exponential exchange (fast + slow amides)
                        # produces a smooth, graceful sigmoidal curve on log time.
                        fast = 1.0 - math.exp(-time / (0.20 * tau * protection))
                        slow = 1.0 - math.exp(-time / (1.35 * tau * protection))
                        fraction = 0.88 * (0.36 * fast + 0.64 * slow)
                    signals.append(_DemoSignal(
                        sequence=seq, charge=charge,
                        apex_rt_min=rt,
                        rt_sigma_min=.015, amplitude=1e5,
                        uptake_fraction=fraction,
                    ))
                suffix = 'ref' if role == 'reference' else 'FD' if role == 'fully_deuterated' else f'{time}s'
                path = root / f'{state.lower()}_{suffix}.mzXML'
                _write_demo_mzxml(path, signals, is_reference=role == 'reference', n_scans=2000)
                files.append(InputFileEntry(
                    path=str(path), role=role, state=state,
                    timepoint_sec=float(time), replicate=1,
                    reference_group=f'{state.lower()}_rep1', name=path.name,
                ))
        return build_project(
            project_dir=output_dir, project_name='Apo_Bound_Demo',
            peptide_list_path=table,
            fasta_path=fasta,
            column_mapping=PeptideColumnMapping(sequence='Sequence', start='Start', end='End', charge='Charge', rt='RT_min'),
            input_files=files, config=AnalysisConfig(d2o_fraction=.90),
        )
