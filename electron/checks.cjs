const assert = require('node:assert/strict');
const { mkdtempSync, realpathSync, writeFileSync } = require('node:fs');
const { rm } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const test = require('node:test');
const { bundledPython, Connection, sshArgs } = require('./dist/connection');

function removeTemp(path) {
  return rm(path, { recursive: true, force: true, maxRetries: 10 });
}

const remote = {
  mode: 'ssh', host: 'user@hxscope', python: '/envs/HX Scope/bin/python',
  source: '', backend: 'custom', port: 8765,
};

test('automatic SSH selects the remote kernel and versions its exact bytes', async t => {
  const { mkdirSync } = require('node:fs');
  const { remoteFiles } = require('./dist/connection');
  const root = mkdtempSync(join(tmpdir(), 'hxscope-native-'));
  t.after(() => removeTemp(root));
  const source = join(root, 'hxscope');
  const libs = join(source, '_native');
  mkdirSync(libs, { recursive: true });
  writeFileSync(join(root, 'server.py'), 'pass\n');
  writeFileSync(join(source, 'NATIVE_NOTICE.txt'), 'test\n');
  const paths = { resources: root, source: root };
  const targets = ['Linux-aarch64.so', 'Linux-x86_64.so', 'Darwin-arm64.dylib'];
  const data = Buffer.from([0, 255, 13, 10, 1]);
  for (const name of [...targets, 'Windows-AMD64.dll']) writeFileSync(join(libs, name), data);
  const versions = new Set();
  for (const name of targets) {
    const remote = remoteFiles(paths, name.split('.')[0]);
    const key = 'hxscope/_native/' + name;
    assert.deepEqual(Object.keys(remote.files).filter(k => k.startsWith('hxscope/_native/')), [key]);
    assert.deepEqual(Buffer.from(remote.files[key], 'base64'), data);
    versions.add(remote.version);
  }
  assert.equal(versions.size, targets.length);
  writeFileSync(join(libs, targets[0]), Buffer.from([1]));
  assert.ok(!versions.has(remoteFiles(paths, 'Linux-aarch64').version));
  assert.throws(() => remoteFiles(paths, '../unexpected'));
});

test('managed SSH quotes the executable and keeps configuration out of the command', () => {
  const args = sshArgs({ ...remote, sshPort: 2222, source: '/private/backend' }, '/tmp/api', 41553);
  assert.ok(args.includes('/tmp/api:127.0.0.1:41553'));
  assert.deepEqual(args.slice(-5, -1), ['-p', '2222', '--', remote.host]);
  assert.match(args.at(-1), /^exec '\/envs\/HX Scope\/bin\/python' /);
  assert.ok(!args.join(' ').includes('/private/backend'));
});

test('attach starts forwarding without a remote command', () => {
  const args = sshArgs({ ...remote, backend: 'attach' }, '/tmp/api', remote.port);
  assert.deepEqual(args.slice(-3), ['-N', '--', remote.host]);
  assert.ok(args.includes('/tmp/api:127.0.0.1:8765'));
});

test('rejects invalid hosts and ports before launching SSH', () => {
  for (const host of ['-oProxyCommand', 'name with spaces', 'user@', 'host\n', '']) {
    assert.throws(() => sshArgs({ ...remote, host }, '/tmp/api', 8765));
  }
  for (const port of [0, -1, 65536, 1.5, NaN]) {
    assert.throws(() => sshArgs(remote, '/tmp/api', port));
    assert.throws(() => sshArgs({ ...remote, sshPort: port }, '/tmp/api', 8765));
  }
});

const bundle = process.env.HXSCOPE_CHECK_APP;
function bundleResources(root) {
  return process.platform === 'darwin' ? join(root, 'Contents', 'Resources') : join(root, 'resources');
}
test('bundled Python generates and exports a private demo', { skip: !bundle }, async t => {
  const resources = bundleResources(bundle);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-check-'));
  const demo = join(temp, 'Demo.hdxproj');
  const connection = new Connection({ mode: 'local', demo: true }, assert.fail);
  t.after(() => {
    connection.stop();
    return removeTemp(temp);
  });
  await connection.start({ resources, demo, python: bundledPython(resources) });
  assert.deepEqual((await (await connection.api('/api/health')).json()).native, { deconvolution: true, unimodal: true });
  const project = await (await connection.api('/api/project')).json();
  assert.equal(project.peptides.length, 6);
  assert.equal(project.files.length, 6);
  const csv = await (await connection.api('/api/export/csv')).text();
  assert.match(csv, /GSHMTQVHVDGV/);
  for (const peptide of project.peptides) {
    assert.equal(project.protein_sequence.slice(peptide.start - 1, peptide.end), peptide.sequence);
  }
  const exported = join(temp, 'export.hxms');
  writeFileSync(exported, await (await connection.api('/api/export/hxms')).text());
  const load = () => connection.api('/api/import/load-hxms', new Request('http://localhost/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ hxms_path: exported, output_dir: join(temp, 'Reloaded.hdxproj') }),
  }));
  const imported = await (await load()).json();
  assert.equal(imported.peptides_count, 6);
  assert.equal(imported.measurements_count, 36);
  assert.equal((await load()).status, 400);
  connection.stop();
  await assert.rejects(connection.api('/api/project'), /Disconnected/);
});

test('SSH addresses support aliases, ports and common pasted commands', () => {
  const {parseAddress} = require('./dist/target');
  assert.deepEqual(parseAddress(' lab '), {host: 'lab', sshPort: undefined});
  for (const input of ['ssh -p 2200 me@lab', 'me@lab:2200']) {
    assert.deepEqual(parseAddress(input), {host: 'me@lab', sshPort: 2200});
  }
  assert.throws(() => parseAddress('ssh -o ProxyCommand=x lab'));
  assert.throws(() => parseAddress('ssh -p 22 lab:23'));
  const args = sshArgs({...remote, backend: 'auto'}, '/tmp/api', 8765);
  assert.ok(!args.at(-1).includes(remote.python));
  assert.match(args.at(-1), /exec .*sh -c/);
});

test('lists explicit SSH aliases without wildcards or host credentials', async t => {
  const {sshAliases} = require('./dist/hosts');
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-hosts-'));
  t.after(() => removeTemp(temp));
  const file = join(temp, 'config');
  writeFileSync(file, 'Host a b # c\n  HostName secret\n  User user\nhost=d a\nHost * !other *.org\n');
  assert.deepEqual(await sshAliases(file), ['a','b','d']);
  assert.deepEqual(await sshAliases(file + '.missing'), []);
});

test('on-demand runtimes match the server architecture', () => {
  const { runtimeFor } = require('./dist/runtime');
  const versions = new Set();
  for (const arch of ['x86_64', 'aarch64']) {
    const runtime = runtimeFor(__dirname, 'Linux-' + arch);
    versions.add(runtime.version);
    for (const [url, digest] of Object.entries(runtime.files)) {
      assert.match(digest, /^[a-f0-9]{64}$/);
      assert.ok(url.includes(arch) || url.endsWith('-any.whl'));
    }
  }
  assert.equal(versions.size, 2);
  assert.ok(runtimeFor(__dirname, 'Darwin-arm64').mac);
  assert.throws(() => runtimeFor(__dirname, '../unknown'));
});

test('the SSH installer rejects a corrupted payload before launching Python', { skip: process.platform === 'win32' }, t => {
  const { spawnSync } = require('node:child_process');
  const { readdirSync } = require('node:fs');
  const home = mkdtempSync(join(tmpdir(), 'hxscope-runtime-'));
  t.after(() => removeTemp(home));
  const command = sshArgs({ ...remote, backend: 'auto' }, '/tmp/api', 8765).at(-1);
  const result = spawnSync('/bin/sh', ['-c', command], {
    env: { HOME: home, PATH: '/usr/bin:/bin' },
    input: 'test\n' + '0'.repeat(64) + ' 4\nbad!', encoding: 'utf8',
  });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Failed to verify/);
  assert.deepEqual(readdirSync(join(home, '.hxscope-server/python')), []);
});

test('SSH aliases include quoted globs and terminate cyclic includes', async t => {
  const { sshAliases } = require('./dist/hosts');
  const temp = mkdtempSync(join(tmpdir(), 'hxscope hosts-'));
  t.after(() => removeTemp(temp));
  const config = join(temp, 'config');
  writeFileSync(config, 'Host main\nInclude "' + temp + '/*.conf"\n');
  writeFileSync(join(temp, 'a.conf'), 'Host alpha\nInclude "' + config + '"\n');
  writeFileSync(join(temp, 'b.conf'), 'Host beta * alpha\n');
  assert.deepEqual(await sshAliases(config), ['main', 'alpha', 'beta']);
});

test('failed builds release the destination for a retry', { skip: !bundle }, async t => {
  const { existsSync, readdirSync } = require('node:fs');
  const resources = bundleResources(bundle);
  const dir = mkdtempSync(join(tmpdir(), 'hxscope-build-'));
  const connection = new Connection({ mode: 'local', demo: false }, assert.fail);
  t.after(() => {
    connection.stop();
    return removeTemp(dir);
  });
  await connection.start({ resources, python: bundledPython(resources) });
  const output = join(dir, 'Analysis.hdxproj');
  const table = join(dir, 'peptides.csv');
  const run = join(dir, 'reference.mzML');
  writeFileSync(table, 'Sequence,Charge\nGSHMTQVHVDGV,2\n');
  writeFileSync(run, 'invalid');
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await connection.api('/api/import/build', new Request('http://localhost/', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_name: 'Analysis', output_dir: output, peptide_list_path: table,
        protein_sequence: 'GSHMTQVHVDGV',
        column_mapping: { sequence: 'Sequence', charge: 'Charge' }, files: [{ path: run, role: 'reference' }],
      }),
    }));
    assert.equal(response.status, 200);
    let job = await response.json();
    for (let i = 0; i < 200 && ['queued','running'].includes(job.status); i++) {
      await new Promise(resolve => setTimeout(resolve, 50));
      job = await (await connection.api('/api/jobs/' + job.job_id)).json();
    }
    assert.equal(job.status, 'failed');
    assert.equal(existsSync(output), false);
    assert.ok(!readdirSync(dir).some(name => name.startsWith('.hxscope-build-')));
  }
});

test('bad projects leave the session intact and review history spans peptides', { skip: !bundle }, async t => {
  const { mkdirSync, readdirSync } = require('node:fs');
  const resources = bundleResources(bundle);
  const dir = mkdtempSync(join(tmpdir(), 'hxscope-history-'));
  const demo = join(dir, 'Review.hdxproj');
  const c = new Connection({ mode: 'local', demo: true }, assert.fail);
  t.after(() => { c.stop(); return removeTemp(dir); });
  await c.start({ resources, demo, python: bundledPython(resources) });
  const post = (url, body, expected) => c.api('/api/' + url, new Request('http://localhost/', {
    method: 'POST', body: JSON.stringify(body), headers: {
      'Content-Type': 'application/json', ...(expected && { 'X-HXScope-Project': encodeURIComponent(expected) }),
    },
  }));
  const summary = async () => (await c.api('/api/project')).json();
  const first = await summary();
  const bad = join(dir, 'Broken.hdxproj');
  mkdirSync(bad);
  for (const data of ['', 'Invalid SQLite data']) {
    writeFileSync(join(bad, 'project.sqlite'), data);
    assert.equal((await post('project/open', { project_dir: bad })).status, 422);
    assert.equal((await summary()).project_dir, first.project_dir);
  }
  assert.equal((await post('peptides/1/reviewed', { reviewed: true }, bad)).status, 409);
  for (const id of [1, 2]) {
    assert.equal((await post('peptides/' + id + '/reviewed', { reviewed: true }, first.project_dir)).status, 200);
  }
  assert.equal((await summary()).reviewed_count, 2);
  assert.equal(readdirSync(join(demo, '.hxscope-backups')).length, 1);
  await post('project/open', { project_dir: demo });
  for (const [direction, count] of [['undo',1], ['undo',0], ['redo',1], ['redo',2], ['undo',1]]) {
    assert.equal((await (await post('project/history/' + direction, {})).json()).reviewed_count, count);
  }
  await post('peptides/3/reviewed', { reviewed: true });
  assert.equal((await post('project/history/redo', {})).status, 409);
  assert.equal((await summary()).peptides[1].reviewed, false);
  assert.equal((await summary()).peptides[2].reviewed, true);
});

test('a project has one desktop writer and can be reopened after switching', { skip: !bundle }, async t => {
  const { cpSync, symlinkSync } = require('node:fs');
  const resources = bundleResources(bundle);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-writer-'));
  const demo = join(temp, 'First.hdxproj');
  const other = join(temp, 'Other.hdxproj');
  const alias = join(temp, 'Alias.hdxproj');
  const clients = [true, false].map(demo => new Connection({ mode: 'local', demo }, assert.fail));
  t.after(() => {
    clients.forEach(c => c.stop());
    return removeTemp(temp);
  });
  await Promise.all(clients.map(c => c.start({ resources, demo, python: bundledPython(resources) })));
  const open = (n, project_dir) => clients[n].api('/api/project/open', new Request('http://localhost/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_dir }),
  }));
  symlinkSync(demo, alias, process.platform === 'win32' ? 'junction' : 'dir');
  cpSync(demo, other, { recursive: true });
  const busy = await open(1, alias);
  assert.equal(busy.status, 409);
  assert.ok(clients[0].backendId);
  assert.equal((await busy.json()).owner, clients[0].backendId);
  assert.equal((await open(0, demo)).status, 200);
  assert.equal((await open(1, demo)).status, 409);
  assert.equal((await open(0, other)).status, 200);
  assert.equal((await open(1, demo)).status, 200);
});

test('missing or damaged spectra cannot replace an active project', { skip: !bundle }, async t => {
  const { cpSync, readFileSync, unlinkSync } = require('node:fs');
  const resources = bundleResources(bundle);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-slices-'));
  const demo = join(temp, 'Valid.hdxproj');
  const bad = join(temp, 'Broken.hdxproj');
  const connection = new Connection({ mode: 'local', demo: true }, assert.fail);
  t.after(() => {
    connection.stop();
    return removeTemp(temp);
  });
  await connection.start({ resources, demo, python: bundledPython(resources) });
  cpSync(demo, bad, { recursive: true });
  const file = join(bad, 'slices', 'file_0001.slices');
  const bytes = readFileSync(file);
  const open = () => connection.api('/api/project/open', new Request('http://localhost/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_dir: bad }),
  }));
  for (const offset of [null, 0, 42, bytes.length - 1]) {
    if (offset === null) unlinkSync(file);
    else {
      const damaged = Buffer.from(bytes);
      damaged[offset] ^= 1;
      writeFileSync(file, damaged);
    }
    const result = await open();
    assert.equal(result.status, 422);
    assert.match((await result.json()).detail, /file_0001\.slices/);
    const summary = await (await connection.api('/api/project')).json();
    assert.equal(realpathSync.native(summary.project_dir), realpathSync.native(demo));
    assert.equal((await connection.api('/api/peptides/1')).status, 200);
  }
  writeFileSync(file, bytes);
  assert.equal((await open()).status, 200);
  unlinkSync(file);
  assert.equal((await connection.api('/api/peptides/1')).status, 422);
});

test('sample roles and reference groups update uptake in the same review edit', { skip: !bundle }, async t => {
  const resources = bundleResources(bundle);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-uptake-'));
  const demo = join(temp, 'Demo.hdxproj');
  const c = new Connection({ mode: 'local', demo: true }, assert.fail);
  t.after(async () => { await c.stop(); return removeTemp(temp); });
  await c.start({ resources, demo, python: bundledPython(resources) });
  const call = async (path, data) => {
    const result = await c.api('/api/' + path, data && new Request('http://localhost/', {
      method: path === 'project/settings' ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }));
    const body = await result.json();
    assert.equal(result.status, 200, body.detail);
    return body;
  };
  const project = await call('project');
  const fd = project.files.find(f => f.role === 'fully_deuterated');
  const row = async (id = 2) => (await call('peptides/1')).rows.find(r => r.file.file_id === id).measurement;
  const before = await row();
  const expected = 100 * before.uptake_da / ((await call('peptides/1')).peptide.max_exchangeable * project.config.d2o_fraction);
  const check = async value => assert.ok(Math.abs((await row()).uptake_pct - value) < 1e-8);
  assert.ok(Math.abs(expected - before.uptake_pct) > 0.1);
  const settings = file => call('project/settings', { files: [file] });
  await settings({ ...fd, role: 'deuterated', timepoint_sec: 20000 });
  await check(expected);
  await call('project/history/undo', {});
  await check(before.uptake_pct);
  await call('project/history/redo', {});
  await check(expected);
  await settings(fd);
  await check(before.uptake_pct);
  await call('peptides/1/files/2/confidence', { confidence: 'medium' });
  await settings({ ...fd, reference_group: 'separate' });
  await check(before.uptake_pct);
  assert.equal((await row()).is_manual, true);
  await call('peptides/1/files/2/reset', {});
  await check(before.uptake_pct);
  await settings({ ...fd, role: 'reference' });
  await check(expected);
  assert.equal((await row(fd.file_id)).uptake_da, 0);
  assert.equal((await row(fd.file_id)).uptake_pct, 0);
});

test('cancelling a prepared project preserves the current session and releases the candidate', { skip: !bundle }, async t => {
  const { cpSync } = require('node:fs');
  const resources = bundleResources(bundle);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-prepare-'));
  const demo = join(temp, 'First.hdxproj');
  const other = join(temp, 'Second.hdxproj');
  const c = new Connection({ mode: 'local', demo: true }, assert.fail);
  t.after(async () => { await c.stop(); return removeTemp(temp); });
  await c.start({ resources, demo, python: bundledPython(resources) });
  cpSync(demo, other, { recursive: true });
  const prepare = (path = '') => c.api('/api/project/prepare' + path, new Request('http://localhost/', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ project_dir: other }),
  }));
  const current = async () => (await (await c.api('/api/project')).json()).project_dir;
  const original = await current();
  const { token } = await (await prepare()).json();
  assert.ok(token);
  assert.equal(await current(), original);
  assert.equal((await prepare('/' + token + '/discard')).status, 200);
  assert.equal((await prepare('/' + token + '/activate')).status, 409);
  assert.equal(await current(), original);
  const next = await (await prepare()).json();
  assert.equal((await prepare('/' + next.token + '/activate')).status, 200);
  assert.equal(realpathSync.native(await current()), realpathSync.native(other));
});

async function exportFixture(t) {
  const resources = bundleResources(bundle);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-export-'));
  const demo = join(temp, 'Demo.hdxproj');
  const c = new Connection({ mode: 'local', demo: true }, assert.fail);
  t.after(async () => { await c.stop(); return removeTemp(temp); });
  await c.start({ resources, demo, python: bundledPython(resources) });
  const project = await (await c.api('/api/project')).json();
  const edit = async (path, data) => {
    const result = await c.api('/api/' + path, new Request('http://localhost/', {
      method: path === 'project/settings' ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }));
    const body = await result.json();
    assert.equal(result.status, 200, body.detail);
    return body;
  };
  const read = async (query = '') => {
    const response = await c.api('/api/export/hxms?' + query);
    assert.equal(response.status, 200);
    const lines = (await response.text()).split('\n');
    const rows = lines.filter(line => line.startsWith('TP ')).map(line => line.split(/\s+/));
    const matches = lines.filter(line => line.startsWith('MATCH ')).map(line => line.split(/\s+/));
    assert.deepEqual(rows.map(row => Number(row[1])), rows.map((_, i) => i));
    assert.deepEqual(matches.map(row => row[1]), query.includes('match_mode=none') ? [] : rows.map(row => row[1]));
    return { rows, matches };
  };
  const file = id => project.files.find(f => f.file_id === id);
  await edit('project/settings', { files: [2, 3].map(id => ({ ...file(id), replicate: 2 })) });
  return { read, edit, file };
}

test('HXMS export assigns shared references and MATCH spectra to each destination REP once', { skip: !bundle }, async t => {
  const { read, edit, file } = await exportFixture(t);
  for (const mode of ['fine', 'centroid', 'none']) {
    const { rows, matches } = await read('match_mode=' + mode);
    assert.equal(rows.length, 42);
    for (const start of new Set(rows.map(row => row[3]))) {
      const refs = rows.filter(row => row[3] === start && Number(row[7]) === 0);
      assert.deepEqual(refs.map(row => row[5]), ['0', '1']);
      assert.equal(refs[0][9], refs[1][9]);
      if (matches.length) assert.deepEqual(matches[refs[0][1]].slice(2), matches[refs[1][1]].slice(2));
    }
  }
  await edit('project/settings', { files: [2, 3].map(id => ({ ...file(id), replicate: 2, reference_group: 'shared' })) });
  const shared = await read();
  assert.deepEqual(shared.rows.filter(row => row[3] === '1' && Number(row[7]) === 0).map(r => r[5]), ['0', '1']);
  await edit('project/settings', { files: [
    { ...file(4), role: 'reference', replicate: 2, reference_group: 'second' },
    ...[2, 3].map(id => ({ ...file(id), replicate: 2, reference_group: 'second' })),
  ] });
  const { rows } = await read();
  const refs = rows.filter(row => row[3] === '1' && Number(row[7]) === 0);
  assert.deepEqual(refs.map(row => row[5]), ['0', '1']);
  assert.notEqual(refs[0][9], refs[1][9]);
  await edit('peptides/1/files/4/confidence', { confidence: 'excluded' });
  const independent = await read();
  assert.deepEqual(independent.rows.filter(row => row[3] === '1' && Number(row[7]) === 0).map(r => r[5]), ['0']);
});

test('HXMS export never reinstates rejected or filtered references', { skip: !bundle }, async t => {
  const { read, edit } = await exportFixture(t);
  const first = rows => rows.filter(row => row[3] === '1');
  const confidence = value => edit('peptides/1/files/1/confidence', { confidence: value });
  await confidence('excluded');
  for (const flag of [true, false]) {
    const { rows } = await read('respect_peptide_qc=' + flag);
    assert.equal(first(rows).length, 5);
    assert.ok(first(rows).every(row => Number(row[7]) !== 0));
    assert.equal(rows.filter(row => Number(row[7]) === 0).length, 10);
  }
  await confidence('low');
  assert.equal(first((await read('include_confidences=high,medium')).rows).length, 5);
  assert.equal(first((await read()).rows).length, 7);
  await edit('peptides/1/qc', { confidence: 'excluded' });
  assert.equal(first((await read()).rows).length, 0);
  assert.equal(first((await read('respect_peptide_qc=false')).rows).length, 7);
});

test('RT and mask sync keep rejected reference, FD and sample rows out of HXMS', { skip: !bundle }, async t => {
  const { read, edit, file } = await exportFixture(t);
  const rejected = [1, 2, 6];
  for (const id of rejected) {
    await edit(`peptides/1/files/${id}/confidence`, { confidence: 'excluded' });
  }
  const check = async (action, payload) => {
    const { rows } = await edit('peptides/1/' + action, { reference_group: file(1).reference_group, ...payload });
    for (const id of rejected) {
      assert.equal(rows.find(r => r.file.file_id === id).measurement.confidence, 'excluded');
    }
    const exported = (await read()).rows.filter(row => row[3] === '1');
    assert.equal(exported.length, 3);
    assert.ok(exported.every(row => Number(row[7]) > 0 && Number(row[7]) !== file(2).timepoint_sec));
    return rows.find(r => r.file.file_id === 3).measurement;
  };
  const active = await check('sync-mask', { masked_channels: [], include_reference: false });
  await check('sync-rt', { rt_start_min: active.rt_start_min, rt_end_min: active.rt_end_min });
  const updated = await check('sync-mask', { masked_channels: [1], include_reference: true });
  assert.deepEqual(updated.masked_channels, [1]);
});

async function analysisFixture(t, parallel = false) {
  const resources = bundleResources(bundle);
  const python = bundledPython(resources);
  const temp = mkdtempSync(join(tmpdir(), 'hxscope-analysis-'));
  const c = new Connection({ mode: 'local', demo: false }, assert.fail);
  t.after(async () => { await c.stop(); return removeTemp(temp); });
  require('node:child_process').execFileSync(python, ['-I', '-B', '-c', `
from pathlib import Path
from hxscope.demo import _DemoSignal, _write_demo_mzxml
import hxscope.demo as demo
import shutil
for name, uptake in [('ref', 0), ('fd1', .90), ('fd2', .72), ('d30', .22), ('d100', .42)]:
    signal = _DemoSignal('GSHMTQVHVDGV', 2, 3.2, .08, 1e6, uptake)
    path = _write_demo_mzxml(Path(name + '.mzXML'), [signal], name == 'ref')
    if ${parallel ? 'True' : 'False'} and name.startswith('d'):
        with path.open('ab') as out:
            out.write(b' ' * (10 * 1024 * 1024))
shutil.copyfile('d30.mzXML', 'copy.mzXML')
natural = demo.natural_isotope_distribution
def interference(*args):
    bins = natural(*args).copy()
    bins[1] *= 1.45
    bins[2] *= 1.75
    return bins
demo.natural_isotope_distribution = interference
_write_demo_mzxml(Path('shifted.mzXML'), [_DemoSignal('GSHMTQVHVDGV', 2, 3.2, .08, 1e6, 0)], True)
`], { cwd: temp });
  const table = join(temp, 'peptides.csv');
  writeFileSync(table, 'Sequence,Charge,RT,Start,End\nGSHMTQVHVDGV,2,3.2,1,12\n');
  await c.start({ resources, python });
  const call = async (path, data) => {
    const result = await c.api('/api/' + path, data && new Request('http://localhost/', {
      method: path === 'project/settings' ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }), 10000);
    const body = await result.json();
    assert.equal(result.status, 200, body.detail);
    return body;
  };
  const file = (name, role, timepoint_sec = 0, replicate = 1) => ({
    path: join(temp, name + '.mzXML'), role, timepoint_sec, replicate,
  });
  const fasta = join(temp, 'protein.fasta');
  writeFileSync(fasta, '>Protein\nGSHMTQVHVDGV\n');
  let count = 0;
  const build = async files => {
    const output = join(temp, 'Analysis-' + (++count) + '.hdxproj');
    let job = await call('import/build', {
      project_name: 'Analysis', output_dir: output, auto_open: false, peptide_list_path: table, fasta_path: fasta,
      column_mapping: { sequence: 'Sequence', charge: 'Charge', start: 'Start', end: 'End', rt: 'RT', rt_unit: 'min' },
      files,
    });
    const deadline = Date.now() + (parallel ? 60000 : 20000);
    while (['queued', 'running'].includes(job.status) && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 100));
      job = await call('jobs/' + job.job_id);
    }
    assert.equal(job.status, 'completed', job.message);
    return call('project/open', { project_dir: output });
  };
  const rows = async () => (await call('peptides/1')).rows;
  const samples = async () => (await rows()).filter(r => r.file.role === 'deuterated')
    .map(r => [r.measurement.uptake_da, r.measurement.uptake_pct]);
  const exportText = async () => (await c.api('/api/export/hxms')).text();
  const hxms = async () => (await exportText()).split('\n')
    .filter(line => line.startsWith('TP ')).map(line => line.split(/\s+/));
  return { call, build, file, rows, samples, hxms, exportText, temp };
}

for (const parallel of [false, true]) {
  test(`local ${parallel ? 'parallel' : 'serial'} analysis keeps FD calibration stable`, { skip: !bundle }, async t => {
    const { call, build, file, rows, samples } = await analysisFixture(t, parallel);
    const project = await build([file('ref', 'reference', 0, 1), file('fd1', 'fully_deuterated', -1, 1),
        file('fd2', 'fully_deuterated', -1, 2), file('d30', 'deuterated', 30, 1), file('d100', 'deuterated', 100, 2)]);
    const initial = await samples();
    assert.equal(initial.length, 2);
    assert.ok(initial.every(([da, pct]) => da > 0 && pct > 0));
    await call('project/settings', { d2o_fraction: 0.85 });
    await call('project/settings', { d2o_fraction: project.config.d2o_fraction });
    assert.deepEqual(await samples(), initial);
    const fd = (await rows()).find(r => r.file.name === 'fd2.mzXML');
    const mark = confidence => call(`peptides/1/files/${fd.file.file_id}/confidence`, { confidence });
    await mark('high');
    assert.deepEqual(await samples(), initial);
    await mark('excluded');
    const fallback = await samples();
    assert.notDeepEqual(fallback, initial);
    await mark('low');
    assert.deepEqual(await samples(), initial);
    await mark('high');
    assert.deepEqual(await samples(), initial);
  });
}

test('reference selection survives settings edits and reopen', { skip: !bundle }, async t => {
  const { build, file, call, samples, rows } = await analysisFixture(t);
  const p = await build([file('shifted', 'reference'), file('ref', 'reference', 0, 2),
    file('d30', 'deuterated', 30), file('d100', 'deuterated', 100, 2)]);
  const initial = await samples();
  await call('project/settings', { d2o_fraction: .85 });
  await call('project/settings', { d2o_fraction: p.config.d2o_fraction });
  await call('project/open', { project_dir: p.project_dir });
  assert.deepEqual(await samples(), initial);
  const [first, best, sample] = await rows();
  assert.ok(best.measurement.r2 > first.measurement.r2);
  assert.equal(sample.ref_centroid_mz, best.measurement.observed_centroid_mz);
});

test('reference edits cascade to shared REPs through reset, undo and redo', { skip: !bundle }, async t => {
  const { build, file, call, samples, rows } = await analysisFixture(t);
  const p = await build([file('shifted', 'reference'), file('d30', 'deuterated', 30),
    { ...file('copy', 'deuterated', 30, 2), reference_group: 'rep2' }]);
  const initial = await samples();
  const { rt_start_min, rt_end_min, fit_mode } = (await rows())[0].measurement;
  const mask = { rt_start_min, rt_end_min, fit_mode, masked_channels: [1], fast_patch: true };
  await call('peptides/1/files/1/evaluate', mask);
  const edited = await samples();
  assert.notDeepEqual(initial[0], edited[0]);
  assert.deepEqual(edited[0], edited[1]);
  await call('project/open', { project_dir: p.project_dir });
  assert.deepEqual(await samples(), edited);
  await call('peptides/1/files/1/reset', {});
  assert.deepEqual(await samples(), initial);
  await call('project/history/undo', {});
  assert.deepEqual(await samples(), edited);
  await call('project/history/redo', {});
  assert.deepEqual(await samples(), initial);
  await call('peptides/1/sync-mask', { masked_channels: [1], include_reference: true, reference_group: 'default' });
  assert.deepEqual((await samples())[1], edited[1]);
  assert.deepEqual((await rows())[2].measurement.masked_channels, []);
});

test('reference groups sharing state and REP retain independent HXMS baselines', { skip: !bundle }, async t => {
  const { build, file, hxms, call } = await analysisFixture(t);
  const pair = (reference_group, ref, sample, time) => [
    file(ref, 'reference'), file(sample, 'deuterated', time),
  ].map(f => ({ ...f, reference_group, state: 'Apo' }));
  const a = pair('np', 'ref', 'd30', 30);
  const b = pair('ap', 'shifted', 'd100', 100);
  await build(a);
  const singleA = await hxms();
  await build(b);
  const singleB = await hxms();
  for (const files of [[...a, ...b], [...b, ...a]]) {
    const p = await build(files);
    const rows = await hxms();
    assert.equal(rows.length, 4);
    assert.deepEqual(rows.map(r => Number(r[7])), [0, 30, 0, 100]);
    assert.deepEqual(rows.map(r => r[5]), ['0', '0', '1', '1']);
    assert.deepEqual(rows.map(r => r.slice(8)), [...singleA, ...singleB].map(r => r.slice(8)));
    const ref = p.files.find(f => f.reference_group === 'ap' && f.role === 'reference');
    await call('peptides/1/files/' + ref.file_id + '/confidence', { confidence: 'excluded' });
    assert.deepEqual((await hxms()).map(r => r[5]), ['0', '0', '1']);
  }
});

test('single-row edits preserve rejection until explicitly cleared', { skip: !bundle }, async t => {
  const { read, edit } = await exportFixture(t);
  for (const id of [2, 1, 6]) {
    const path = 'peptides/1/files/' + id;
    const detail = await edit(path + '/confidence', { confidence: 'excluded' });
    const { rt_start_min, rt_end_min, fit_mode } = detail.rows.find(r => r.file.file_id === id).measurement;
    const before = (await read()).rows.length;
    for (const change of [{ fit_mode: 'centroid' }, { masked_channels: [1] }, { rt_end_min: rt_end_min + .02 }]) {
      await edit(path + '/evaluate', { rt_start_min, rt_end_min, fit_mode, fast_patch: true, ...change });
      assert.equal((await read()).rows.length, before);
    }
    await edit(path + '/confidence', { confidence: 'high' });
    assert.ok((await read()).rows.length > before);
  }
});

test('reference group suggestions do not depend on REP token order', { skip: !bundle }, async t => {
  const { call } = await analysisFixture(t);
  for (const state of ['NP', 'AP', 'FP']) {
    const paths = ['rep2_' + state + '_0s.mzXML', state + '_rep2_30s.mzXML', state + '_100s_rep2.mzXML'];
    const { files } = await call('import/suggest-ms-metadata', { paths });
    for (const f of files) {
      assert.deepEqual([f.state, f.replicate, f.reference_group], [state, 2, state.toLowerCase()]);
    }
  }
});

test('reference shared across states produces no extra control-only REP', { skip: !bundle }, async t => {
  const { build, file, hxms, exportText } = await analysisFixture(t);
  await build([file('ref', 'reference'),
    { ...file('d30', 'deuterated', 30), state: 'NP', reference_group: 'np' },
    { ...file('d100', 'deuterated', 100), state: 'AP', reference_group: 'ap' }]);
  const rows = await hxms();
  assert.deepEqual(rows.map(r => r[5]), ['0', '0', '1', '1']);
  assert.deepEqual(rows.map(r => Number(r[7])), [0, 30, 0, 100]);
  assert.equal(rows[0][9], rows[2][9]);
  assert.match(await exportText(), /^REMARK\s+REP\s+0=NP;1=AP$/m);
});

test('reference group identity survives export, HXMS import and re-export', { skip: !bundle }, async t => {
  const { call, file, build, exportText, temp } = await analysisFixture(t);
  const group = (name, ref, sample, time) => [file(ref, 'reference'), file(sample, 'deuterated', time)]
    .map(f => ({ ...f, reference_group: name, state: 'Apo' }));
  await build([...group('np', 'ref', 'd30', 30), ...group('ap', 'shifted', 'd100', 100)]);
  const hxms = join(temp, 'groups.hxms');
  const text = await exportText();
  writeFileSync(hxms, text);
  const output = join(temp, 'Reopened.hdxproj');
  await call('import/load-hxms', { hxms_path: hxms, output_dir: output, auto_open: false });
  const loaded = await call('project/open', { project_dir: output });
  assert.equal(new Set(loaded.files.map(f => f.state)).size, 2);
  const pairs = raw => {
    const lines = raw.split('\n');
    const rows = lines.filter(l => l.startsWith('TP ')).map(l => l.split(/\s+/));
    const matches = lines.filter(l => l.startsWith('MATCH ')).map(l => l.split(/\s+/)[1]);
    assert.deepEqual(matches, rows.map(r => r[1]));
    const byRep = new Map();
    for (const row of rows) {
      if (!byRep.has(row[5])) byRep.set(row[5], []);
      byRep.get(row[5]).push(Number(row[7]));
    }
    return [...byRep.values()].sort((a, b) => a[1] - b[1]);
  };
  assert.deepEqual(pairs(text), [[0, 30], [0, 100]]);
  assert.deepEqual(pairs(await exportText()), pairs(text));
});

test('recent projects preserve local drives, network shares and server paths', () => {
  const { projectParts } = require('./dist/target');
  for (const [path, parent] of [
    ['C:\\Test.hdxproj', 'C:\\'], ['D:\\HX-MS data\\Test.hdxproj', 'D:\\HX-MS data'],
    ['\\\\lab\\data\\Test.hdxproj', '\\\\lab\\data'], ['/home/data/Test.hdxproj', '/home/data'],
    ['/Test.hdxproj', '/'],
  ]) assert.deepEqual(projectParts(path), { absolute: true, parent, name: 'Test' });
  assert.equal(projectParts('relative.hdxproj').absolute, false);
});

test('TCP forwarding stays on loopback and remote commands use Unix line endings', () => {
  const args = sshArgs({ ...remote, backend: 'auto' }, '127.0.0.1:30123', 40123);
  assert.ok(args.includes('127.0.0.1:30123:127.0.0.1:40123'));
  assert.doesNotMatch(args.at(-1), /\r/);
});

test('loopback backend picks a free port and requires the session token', { skip: !bundle, timeout: 90000 }, async t => {
  const { startLocalPython } = require('./dist/connection');
  const { createInterface } = require('node:readline');
  const { once } = require('node:events');
  const resources = bundleResources(bundle);
  const child = startLocalPython({ resources, python: bundledPython(resources) });
  t.after(() => child.kill());
  const token = require('node:crypto').randomUUID();
  const lines = createInterface({ input: child.stdout });
  const ready = once(lines, 'line');
  child.stdin.write(JSON.stringify({ token, port: 0 }) + '\n');
  const [line] = await ready;
  assert.match(line, /^HXSCOPE_LOCAL [1-9]\d*$/);
  const url = 'http://127.0.0.1:' + line.split(' ')[1] + '/api/health';
  const status = async value => {
    const result = await fetch(url, { headers: { 'x-hxscope-session': value } });
    await result.body?.cancel();
    return result.status;
  };
  for (let i = 0; ; i++) {
    try { assert.equal(await status('wrong'), 403); break; }
    catch (error) {
      if (error.cause?.code !== 'ECONNREFUSED' || i >= 50) throw error;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
  assert.equal(await status(token), 200);
  const closed = once(child, 'close');
  child.stdin.end();
  await closed;
});

const { selectUpdate, download } = require('./dist/updates');
const { UpdateController } = require('./dist/update-controller');

function desktopRelease(version, suffix = 'arm64.dmg') {
  return {
    tag_name: 'desktop-' + version, prerelease: true, draft: false,
    assets: [{ name: 'HXScope-' + version + '-' + suffix, state: 'uploaded', size: 3, digest: 'sha256:' + 'a'.repeat(64) }],
  };
}

test('desktop updates match the platform and compare versions numerically', () => {
  for (const [platform, suffix] of [['darwin-arm64', 'arm64.dmg'], ['win32-x64', 'x64-Setup.exe'], ['linux-x64', 'x86_64.AppImage']]) {
    const entries = [
      { ...desktopRelease('0.3.0', suffix), draft: true },
      desktopRelease('0.1.9', suffix), desktopRelease('0.1.10', suffix),
      { tag_name: 'v0.2.0', assets: [] }, desktopRelease('0.2.1', 'other'),
    ];
    const update = selectUpdate(entries, '0.1.8', platform);
    assert.equal(update.version, '0.1.10');
    assert.ok(update.prerelease);
    assert.ok(update.url.endsWith('/desktop-0.1.10/HXScope-0.1.10-' + suffix));
    assert.equal(selectUpdate(entries, '0.1.10', platform), undefined);
  }
  const invalid = desktopRelease('2.0.0');
  invalid.assets[0].digest = '';
  assert.throws(() => selectUpdate([invalid], '1.0.0', 'darwin-arm64'));
});

test('download rejects truncated or modified assets before installation', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'hxscope-download-'));
  t.after(() => removeTemp(dir));
  const path = join(dir, 'download');
  const asset = selectUpdate([desktopRelease('1.2.0')], '1.1.0', 'darwin-arm64');
  t.mock.method(globalThis, 'fetch', async () => Object.defineProperty(new Response('abc'), 'url', { value: asset.url }));
  const receive = () => download(asset, path, new AbortController().signal, () => {});
  await assert.rejects(receive(), /Invalid installer/);
  assert.ok(!require('node:fs').existsSync(path));
  asset.digest = require('node:crypto').createHash('sha256').update('abc').digest('hex');
  asset.size++;
  await assert.rejects(receive(), /Invalid installer/);
  asset.size--;
  await receive();
  assert.equal(require('node:fs').readFileSync(path, 'utf8'), 'abc');
});

test('updates require consent and wait for all workspaces before restarting once', async () => {
  const asset = selectUpdate([desktopRelease('1.2.0')], '1.1.0', 'darwin-arm64');
  const events = [];
  let idle = false;
  const controller = new UpdateController('1.1.0', () => {}, () => idle, () => events.push('restart'),
    async () => asset, async () => {
      events.push('download');
      return { install: async () => events.push('install'), discard: async () => events.push('discard') };
    });
  await controller.check();
  assert.equal(controller.state.phase, 'available');
  controller.later();
  await controller.check();
  assert.equal(controller.state.phase, 'idle');
  await controller.check(true);
  assert.deepEqual(events, []);
  await Promise.all([controller.update(), controller.update()]);
  assert.equal(controller.state.phase, 'ready');
  assert.deepEqual(events, ['download']);
  idle = true;
  await Promise.all([controller.resume(), controller.resume()]);
  assert.deepEqual(events, ['download', 'install', 'restart']);
});

test('offline startup stays quiet and cancelling a download prevents restart', async () => {
  let offline = true;
  let discarded = false;
  const controller = new UpdateController('1.1.0', () => {}, () => true, assert.fail,
    async () => {
      if (offline) throw Error('Offline');
      return selectUpdate([desktopRelease('1.2.0')], '1.1.0', 'darwin-arm64');
    }, async () => ({ install: assert.fail, discard: async () => { discarded = true; } }));
  await controller.check();
  assert.equal(controller.state.phase, 'idle');
  await controller.check(true);
  assert.equal(controller.state.phase, 'error');
  offline = false;
  await controller.check(true);
  const pending = controller.update();
  controller.later();
  await pending;
  assert.ok(discarded);
  assert.equal(controller.state.phase, 'idle');
});

test('AppImage updates preserve the path and roll back a failed replacement', { skip: process.platform === 'win32' }, async t => {
  const { unixInstall } = require('./dist/install');
  const { execFileSync } = require('node:child_process');
  const { readFileSync } = require('node:fs');
  const dir = mkdtempSync(join(tmpdir(), 'hxscope image '));
  t.after(() => removeTemp(dir));
  const target = join(dir, 'HXScope App.AppImage');
  const original = '#!/bin/sh\nexit 0\n';
  writeFileSync(target, original, { mode: 0o755 });
  for (const stage of ['missing', 'broken', 'working']) {
    const folder = mkdtempSync(join(dir, '.hxscope-update-'));
    const candidate = join(folder, 'new.AppImage');
    const next = '#!/bin/sh\n# Update\nexit ' + (stage === 'broken' ? 1 : 0) + '\n';
    if (stage !== 'missing') writeFileSync(candidate, next, { mode: 0o755 });
    execFileSync('/bin/sh', ['-c', unixInstall, 'hxscope', '2147483647', target, candidate, folder, 'linux']);
    assert.equal(readFileSync(target, 'utf8'), stage === 'working' ? next : original);
  }
});

test('desktop preferences preserve platform defaults and reject conflicting bindings', () => {
  const { defaults, applyPreferences } = require('./dist/preferences');
  for (const mac of [true, false]) {
    const prefs = defaults(mac);
    assert.equal(prefs.keys.settings, mac ? 'Command+,' : 'Control+,');
    assert.equal(prefs.keys.recent, 'Control+R');
    assert.equal(prefs.qcWorkers, 4);
    const updated = applyPreferences(prefs, { keys: { grid: 'B' }, ppmTolerance: 17, autoCheck: false, qcWorkers: 8 }, mac);
    assert.equal(updated.qcWorkers, 8);
    assert.equal(updated.keys.grid, 'B');
    assert.equal(updated.keys.review, 'V');
    assert.equal(prefs.ppmTolerance, 10);
    assert.deepEqual(applyPreferences(defaults(mac), JSON.parse(JSON.stringify(updated)), mac), updated);
    for (const patch of [
      { keys: { grid: 'J' } }, { keys: { recent: 'B' } }, { keys: { grid: 'Bad+Key' } },
      { d2oFraction: 1.1 }, { ntermFastExchange: 1.2 }, { refRtWindow: 0 },
      { ppmTolerance: null }, { fit: 'missing' }, { sshTimeout: -1 }, { autoCheck: 'false' },
      { qcWorkers: 0 }, { qcWorkers: 1.5 }, { qcWorkers: 33 },
    ]) assert.throws(() => applyPreferences(prefs, patch, mac));
  }
});

test('SSH timeout applies to managed sessions and existing servers', () => {
  for (const backend of ['custom', 'attach']) {
    const args = sshArgs({ ...remote, backend }, '/tmp/api', 8765, __dirname, 23);
    assert.ok(args.includes('ConnectTimeout=23'));
    assert.ok(!args.includes('ConnectTimeout=15'));
  }
});

test('file dialog directory memory resolves existing ancestors and bundle parents', async t => {
  const { mkdirSync } = require('node:fs');
  const { resolveExistingDir, rememberedDirForSelection } = require('./dist/file-dialog');
  const root = mkdtempSync(join(tmpdir(), 'hxscope-dialog-'));
  t.after(() => removeTemp(root));
  const nested = join(root, 'exp1', 'raw');
  mkdirSync(nested, { recursive: true });
  const file = join(nested, 'sample.mzML');
  writeFileSync(file, '');

  assert.equal(resolveExistingDir(nested), nested);
  assert.equal(resolveExistingDir(file), nested);
  assert.equal(resolveExistingDir(join(nested, 'missing', 'New_Project.hdxproj')), nested);
  assert.equal(resolveExistingDir('~/exp1/raw', root), nested);
  assert.equal(resolveExistingDir('/nonexistent-hxscope-root-xyz/sub/dir'), undefined);
  assert.equal(resolveExistingDir(''), undefined);

  assert.equal(rememberedDirForSelection([nested], true), nested);
  assert.equal(rememberedDirForSelection([join(nested, 'Demo.hdxproj')], true), nested);
  assert.equal(rememberedDirForSelection([join(nested, 'run1.d')], true), nested);
  assert.equal(rememberedDirForSelection([file], false), nested);
  assert.equal(rememberedDirForSelection([], false), undefined);
});
