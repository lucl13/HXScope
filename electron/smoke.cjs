const assert = require('node:assert/strict');
const { mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { _electron } = require('playwright-core');

async function smoke() {
  const dir = mkdtempSync(join(tmpdir(), 'hxscope-smoke-'));
  const bundle = process.env.HXSCOPE_CHECK_APP;
  const executablePath = bundle ? resolve(bundle, process.platform === 'win32' ? 'HXScope.exe' : 'HXScope') : require('electron');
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
    await demo.click();
    await peptides.first().waitFor();
    assert.equal(await page.locator('.connection-badge').innerText(), 'Local');
    assert.equal(await peptides.count(), 6);
    await desktop.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
    await demo.waitFor();
    await page.getByRole('button', { name: 'Open Recent' }).click();
    await page.getByRole('option').filter({ hasText: 'Demo' }).first().click();
    await peptides.first().waitFor();
    assert.equal(await peptides.count(), 6);
    console.log('Demo, Close Workspace and Open Recent passed.');
    if (process.env.HXSCOPE_CHECK_SSH) {
      await page.evaluate(() => window.hxscope.disconnect());
      await page.getByText('Connect to Host…', { exact: true }).click();
      await page.getByText(process.env.HXSCOPE_CHECK_SSH, { exact: true }).click();
      await page.getByText('Open Project', { exact: true }).waitFor({ timeout: 600000 });
      assert.equal(await page.locator('.connection-badge').innerText(), 'SSH: ' + process.env.HXSCOPE_CHECK_SSH);
      await page.getByText('Open Project', { exact: true }).click();
      await page.getByText('RemoteDemo.hdxproj', { exact: true }).first().dblclick();
      await peptides.first().waitFor();
      console.log('Automatic SSH setup, remote browsing and project open passed.');
    }
  } finally {
    await desktop?.close();
    rmSync(dir, { recursive: true, force: true, maxRetries: 5 });
  }
}

smoke().catch(error => { console.error(error); process.exitCode = 1; });
