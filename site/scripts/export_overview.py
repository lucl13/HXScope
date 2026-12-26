"""Freeze built-in demo results for the lightweight, server-free homepage overview."""
import json
from pathlib import Path
import subprocess
import tempfile

from fastapi.testclient import TestClient
from hxscope.api.app import create_app
from comparison_demo import create_comparison_demo

ROOT = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='hxscope_overview_') as directory:
    project = Path(directory) / 'demo.hdxproj'
    create_comparison_demo(project)
    with TestClient(create_app(project)) as client:
        summary = client.get('/api/project').json()
        details = []
        for index in range(len(summary['peptides'])):
            pid = summary['peptides'][index]['peptide_id']
            detail = client.get(f'/api/peptides/{pid}').json()
            detail['rows'] = [row for row in detail['rows'] if row['file']['role'] == 'deuterated']
            for row in detail['rows']:
                row['file']['path'] = row['file']['name']
                # Preserve original samples around every displayed peak; omit
                # unused reference traces and distant baseline from the static asset.
                xic = row['xic']
                apex = row['measurement']['apex_rt_min']
                indices = [i for i, rt in enumerate(xic['rts']) if abs(rt - apex) <= 0.28]
                xic['rts'] = [round(xic['rts'][i], 4) for i in indices]
                xic['intensities'] = [round(xic['intensities'][i], 1) for i in indices]
                xic['ref_rts'] = []
                xic['ref_intensities'] = []
                envelope = row['envelope']
                envelope.update(residuals=[], raw_mz=[], raw_intensity=[], pfnet=None)
                for key, digits in [('isotope_mzs', 4), ('observed_intensities', 1), ('fitted_intensities', 1)]:
                    envelope[key] = [round(value, digits) for value in envelope[key]]
            details.append(detail)
        payload = {
            'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
            'generator': 'site/scripts/comparison_demo.py:create_comparison_demo',
            'scenario': 'Synthetic Apo/Bound comparison; aligned sharp XIC sigma 0.015 min; bi-exponential exchange kinetics',
            'states': sorted({f['state'] for f in summary['files']}),
            'timepoints': sorted({row['file']['timepoint_sec'] for detail in details for row in detail['rows']}),
            'peptides': details,
        }
        output = ROOT / 'site/src/data/overview.json'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, separators=(',', ':'), allow_nan=False) + '\n')
        print(f'Exported {len(details)} demo peptides from {payload["source_commit"][:7]} to {output}')
