"""Integration checks for the website's real application backend."""
import pytest
from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from comparison_demo import create_comparison_demo
from serve_demo import create_demo_app


@pytest.fixture(scope='module')
def seed(tmp_path_factory):
    path = tmp_path_factory.mktemp('website-demo') / 'seed.hdxproj'
    create_comparison_demo(path)
    return path


def test_real_data_refit_and_session_isolation(seed):
    with TestClient(create_demo_app(seed)) as client:
        a = client.post('/demo-api/session').json()['base_url']
        b = client.post('/demo-api/session').json()['base_url']
        summary = client.get(a + '/api/project').json()
        assert len(summary['peptides']) == 6
        assert len(summary['files']) == 22
        assert {f['state'] for f in summary['files']} == {'Apo', 'Bound'}
        pid = summary['peptides'][0]['peptide_id']
        endpoint = f'/api/peptides/{pid}'
        original = client.get(a + endpoint).json()
        # Equality proves the demo uses the production analysis / serializer,
        # not manually authored plot data or a second renderer's data shape.
        with TestClient(create_app(seed)) as actual:
            assert original == actual.get(endpoint).json()
            grid = client.get(a + '/api/uptake-grid')
            assert grid.status_code == 200
            assert grid.json() == actual.get('/api/uptake-grid').json()

        # Validate the generated acquisition inputs survive the real analysis:
        # both states saturate, Bound exchanges more slowly, and XICs stay narrow.
        series = {}
        for state in ('Apo', 'Bound'):
            rows = sorted((r for r in original['rows'] if r['file']['state'] == state
                           and r['file']['role'] == 'deuterated'),
                          key=lambda r: r['file']['timepoint_sec'])
            assert len(rows) == 9
            series[state] = {r['file']['timepoint_sec']: r['measurement']['uptake_da'] for r in rows}
            assert series[state][10000] > series[state][100] > series[state][1]
            assert abs(series[state][10000] - series[state][3000]) < .02
            for r in rows:
                xic = r['xic']
                halfmax = max(xic['intensities']) / 2
                core = [rt for rt, intensity in zip(xic['rts'], xic['intensities']) if intensity >= halfmax]
                assert len(core) >= 5
                assert .025 < max(core) - min(core) < .055
        apexes = [r['measurement']['apex_rt_min'] for r in original['rows'] if r['file']['role'] == 'deuterated']
        assert max(apexes) - min(apexes) < .01
        assert series['Apo'][100] - series['Bound'][100] > 3

        reviewed = client.post(a + endpoint + '/reviewed', json={'reviewed': True})
        assert reviewed.status_code == 200
        assert reviewed.json()['reviewed'] is True
        assert client.get(b + endpoint).json()['reviewed'] is False
        row = next(r for r in original['rows'] if r['file']['role'] == 'deuterated')
        fid = row['file']['file_id']
        result = client.post(a + endpoint + f'/files/{fid}/evaluate', json={
            'rt_start_min': row['measurement']['rt_start_min'] + .02,
            'rt_end_min': row['measurement']['rt_end_min'],
            'fit_mode': 'centroid', 'masked_channels': [1], 'commit': True,
        })
        assert result.status_code == 200, result.text
        changed = next(r for r in result.json()['rows'] if r['file']['file_id'] == fid)
        assert changed['measurement']['fit_mode'] == 'centroid'
        assert changed['measurement']['masked_channels'] == [1]
        assert changed['measurement']['rt_start_min'] != row['measurement']['rt_start_min']
        assert changed['envelope']['observed_intensities'] != row['envelope']['observed_intensities']
        assert client.get(b + endpoint).json() == original
        patch = client.post(a + endpoint + f'/files/{fid}/confidence', json={
            'confidence': 'low', 'fast_patch': True,
        })
        assert patch.status_code == 200
        assert patch.json()['measurement']['confidence'] == 'low'
        assert client.get(b + endpoint).json() == original
        client.post(a + endpoint + '/undo')  # Undo QC before undoing the fit.
        undo = client.post(a + endpoint + '/undo')
        assert undo.status_code == 200
        reverted = next(r for r in undo.json()['rows'] if r['file']['file_id'] == fid)
        assert reverted['measurement']['fit_mode'] == row['measurement']['fit_mode']
        for ext in ('csv', 'hxms'):
            exported = client.get(a + '/api/export/' + ext)
            assert exported.status_code == 200
            assert len(exported.content) > 100
        for endpoint in ('/api/project/open', '/api/import/browse', '/api/pfnet/run'):
            assert client.post(a + endpoint, json={}).status_code == 403
        assert client.get('/demo-api/s/missing/api/project').status_code == 410


def test_capacity_and_expiry(seed):
    with TestClient(create_demo_app(seed, capacity=1)) as client:
        assert client.post('/demo-api/session').status_code == 200
        assert client.post('/demo-api/session').status_code == 503
    with TestClient(create_demo_app(seed, ttl=-1)) as client:
        base = client.post('/demo-api/session').json()['base_url']
        assert client.get(base + '/api/project').status_code == 410
        assert client.post('/demo-api/session').status_code == 200


def test_curated_gr1_demo_if_present():
    from serve_demo import DEFAULT_GR1_DEMO
    if not (DEFAULT_GR1_DEMO / 'project.sqlite').is_file():
        pytest.skip('Curated GR1 demo bundle not present')
    with TestClient(create_demo_app(DEFAULT_GR1_DEMO)) as client:
        a = client.post('/demo-api/session').json()['base_url']
        b = client.post('/demo-api/session').json()['base_url']
        proj = client.get(a + '/api/project').json()
        assert len(proj['peptides']) == 16
        assert {f['state'] for f in proj['files']} == {'AP', 'FP', 'NP'}
        # Real GR1 has curated multi-confidence rows and SliceStore v2 refit support.
        detail = client.get(a + '/api/peptides/6').json()
        assert len(detail['rows']) == 24
        row = next(r for r in detail['rows'] if r['file']['role'] == 'deuterated')
        fid = row['file']['file_id']
        res = client.post(a + f'/api/peptides/6/files/{fid}/evaluate', json={
            'rt_start_min': row['measurement']['rt_start_min'] + .02,
            'rt_end_min': row['measurement']['rt_end_min'],
            'fit_mode': row['measurement']['fit_mode'],
            'masked_channels': [1],
            'commit': True,
            'fast_patch': True,
        })
        assert res.status_code == 200, res.text
        assert res.json()['measurement']['masked_channels'] == [1]
        # Session B stays isolated and read-only slices symlink remains intact.
        detail_b = client.get(b + '/api/peptides/6').json()
        row_b = next(r for r in detail_b['rows'] if r['file']['file_id'] == fid)
        assert row_b['measurement']['masked_channels'] == row['measurement']['masked_channels']
        assert client.get(a + '/api/uptake-grid').status_code == 200
