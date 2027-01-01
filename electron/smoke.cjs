const assert = require('node:assert/strict');
const { mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { _electron } = require('playwright-core');

async function smoke() {
  const dir = mkdtempSync(join(tmpdir(), 'hxscope-smoke-'));
  const bundle = process.env.HXSCOPE_CHECK_APP;
  const executablePath = bundle
    ? resolve(
        bundle,
        process.platform === 'darwin'
          ? 'Contents/MacOS/HXScope'
          : process.platform === 'win32'
            ? 'HXScope.exe'
            : 'HXScope',
      )
    : require('electron');
  let desktop;
  try {
    desktop = await _electron.launch({
      executablePath, args: [...(bundle ? [] : [__dirname]), '--user-data-dir=' + dir],
      timeout: 90000,
    });
    const page = await desktop.firstWindow();
    page.setDefaultTimeout(90000);
    page.on('pageerror', error => console.error(error.message));
    const demo = page.getByText('Explore the demo', { exact: true });
    const peptides = page.locator('.pep-seq');
    const press = key => page.keyboard.press((process.platform === 'darwin' ? 'Meta+' : 'Control+') + key);
    await demo.waitFor();
    await press(',');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    const workers = settings.getByRole('spinbutton', { name: 'QC worker processes' });
    assert.equal(await workers.inputValue(), '4');
    await workers.fill('2');
    await workers.press('Enter');
    await settings.getByText('Keyboard Shortcuts', { exact: true }).click();
    const grid = settings.getByRole('button', { name: 'Change shortcut for Toggle Uptake Grid' });
    await grid.click();
    await page.keyboard.press('j');
    await settings.getByText('Already assigned to Next Peptide', { exact: true }).waitFor();
    await grid.click();
    await page.keyboard.press('b');
    await grid.getByText('B', { exact: true }).waitFor();
    await press('w');
    await settings.waitFor({ state: 'hidden' });
    const synced = page.waitForResponse(r => r.url().endsWith('/api/mcp/scan-workers') && r.ok());
    await demo.click();
    await peptides.first().waitFor();
    assert.equal((await (await synced).json()).workers, 2);
    await press(',');
    assert.equal(await workers.inputValue(), '2');
    const changed = page.waitForResponse(r => r.url().endsWith('/api/mcp/scan-workers') && r.ok());
    await workers.fill('4');
    await workers.press('Enter');
    assert.equal((await (await changed).json()).workers, 4);
    await settings.getByRole('button', { name: 'Close Settings' }).click();
    await settings.waitFor({ state: 'hidden' });
    assert.equal(await page.locator('.connection-badge').innerText(), 'Local');
    assert.equal(await peptides.count(), 6);
    await page.locator('.tab-item-peptide.active').waitFor();
    await page.locator('.pep-qc-bar').waitFor();
    await page.keyboard.press('b');
    await page.locator('.tab-item-grid.active').waitFor();
    await page.keyboard.press('b');
    await page.locator('.tab-item-peptide.active').waitFor();
    await page.getByRole('button', { name: 'File', exact: true }).click();
    await page.getByRole('menuitem', { name: /New Project/ }).click();
    const wizard = page.getByRole('dialog', { name: /New HX-MS Project/ });
    const next = wizard.getByRole('button', { name: 'Next: Peptide List' });
    const protein = wizard.getByLabel('Full Protein Sequence', { exact: false });
    await protein.waitFor();
    assert.equal(await next.isDisabled(), true);
    assert.equal(await wizard.getByRole('button', { name: /3\. MS Runs/ }).isDisabled(), true);
    await protein.fill('protein.fasta');
    assert.equal(await next.isEnabled(), true);
    await wizard.getByRole('button', { name: 'Paste sequence' }).click();
    await protein.fill('>Protein\n');
    assert.equal(await next.isDisabled(), true);
    await protein.fill('>Protein\nGSHMTQVHVDGVTYTFSNPEEAKK');
    await next.click();
    await wizard.getByRole('button', { name: 'Back' }).click();
    await protein.fill('   ');
    assert.equal(await next.isDisabled(), true);
    await wizard.getByRole('button', { name: 'Cancel', exact: true }).click();
    await wizard.waitFor({ state: 'hidden' });
    await desktop.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
    await demo.waitFor();
    await page.getByRole('button', { name: 'Open Recent' }).click();
    await page.getByRole('option').filter({ hasText: 'Demo' }).first().click();
    await peptides.first().waitFor();
    assert.equal(await peptides.count(), 6);
    await page.evaluate(() => window.hxscope.disconnect());
    await demo.waitFor();
    const cdp = await page.context().newCDPSession(page);
    try {
      for (const type of ['dragEnter', 'dragOver', 'drop']) {
        await cdp.send('Input.dispatchDragEvent', {
          type, x: 300, y: 200, data: { items: [], files: [join(dir, 'Demo.hdxproj')], dragOperationsMask: 1 },
        });
      }
    } finally { await cdp.detach(); }
    await peptides.first().waitFor();
    assert.equal(await peptides.count(), 6);
    assert.equal(desktop.windows().length, 1);
    console.log('Settings, shortcut conflict and remapping, demo, close, recent projects and drag-and-drop passed.');
    if (process.env.HXSCOPE_CHECK_SSH) {
      await page.evaluate(() => window.hxscope.disconnect());
      await page.getByText('Connect to Host…', { exact: true }).click();
      const remoteLive = page.waitForResponse(r => r.url().endsWith('/api/mcp/live') && r.ok(), { timeout: 300000 });
      await page.getByText(process.env.HXSCOPE_CHECK_SSH, { exact: true }).click();
      const openBtn = page.getByText('Open Project', { exact: true });
      const errBanner = page.locator('.connection-panel .error-banner');
      await Promise.race([
        openBtn.waitFor({ timeout: 300000 }),
        errBanner.waitFor({ timeout: 300000 }).then(async () => {
          throw new Error('SSH connection failed: ' + await errBanner.innerText());
        }),
      ]);
      assert.equal(await page.locator('.connection-badge').innerText(), 'SSH: ' + process.env.HXSCOPE_CHECK_SSH);
      await openBtn.click();
      await page.getByText('RemoteDemo.hdxproj', { exact: true }).first().dblclick();
      await peptides.first().waitFor();
      const url = (await remoteLive).url().replace(/mcp\/live$/, 'health');
      const health = await page.evaluate(async u => (await fetch(u)).json(), url);
      assert.deepEqual(health.native, { deconvolution: true, unimodal: true });
      console.log('Automatic SSH setup, remote browsing and project open passed.');
    }
  } finally {
    await desktop?.close();
    rmSync(dir, { recursive: true, force: true, maxRetries: 5 });
  }
}

smoke().catch(error => { console.error(error); process.exitCode = 1; });
