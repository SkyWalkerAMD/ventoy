'use strict';

// Exercise the shipped HTML and JavaScript in a headless browser with an in-memory API.
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const test = require('node:test');

function installAPI() {
  const machine = {id:'node-id',name:'QA-NODE',mac:'02:00:00:00:00:01',serial:'QA',disk_serial:'QA-DISK',firmware:'uefi'};
  const image = {path:'rocky-9.iso',suggested_profile:'rocky-9'};
  const entry = {id:'menu-id',label:'QA menu',iso:image.path,profile:'rocky-9',enabled:false,username:'qaadmin',ssh_key:'ssh-ed25519 fixture',preparation:{prepared_at:'2025-01-01T00:00:00Z'}};
  const expires = '2025-01-02T00:00:00Z';
  window.fixture = {
    requests:[], rejectAcceptance:false,
    overview:{version:'controller-build',machines:[machine],images:[image,{path:'custom.iso'}],
      profiles:[{id:'rocky-9',label:'Rocky 9',os:'rocky',installer:'kickstart'}],warnings:[],pxe_entries:[entry],
      jobs:[{id:'old',machine,iso:image.path,os:'rocky',profile:'rocky-9',state:'expired',expires,created:expires,events:[]}]},
  };
  sessionStorage.setItem('ventoy-token','fixture');
  window.setInterval = callback => { window.pollOverview = callback; };
  window.fetch = async (url, options={}) => {
    const method = options.method || 'GET';
    const body = options.body ? JSON.parse(options.body) : undefined;
    fixture.requests.push({url,method,body});
    let value = {}, ok = true;
    if (url === '/api/overview') value = fixture.overview;
    else if (url === '/api/acceptance' && method === 'GET') value = {release:fixture.overview.version,entries:[entry],records:[]};
    else if (url === '/api/acceptance' && method === 'POST') {ok=!fixture.rejectAcceptance; value={error:'fixture save failed'};}
    else if (url === '/api/operations') value = {version:fixture.overview.version,entries:[{iso:entry.iso,current:true}],active_tasks:[]};
    else if (url === '/api/operations/audit') {
      ok=!fixture.rejectAudit;
      value=ok?{version:fixture.overview.version,tools_deb_matches:true,tools_rpm_matches:true,entries:[{iso:entry.iso,passed:false,problems:['missing file: menu.cfg']}]}:{error:'fixture audit unavailable'};
    }
    else if (url !== '/api/installer-cache' && url !== '/api/pxe/entries/menu-id') throw new Error('Unexpected request: '+url);
    return {ok,status:ok?200:400,json:async()=>value};
  };
}

async function verifyConsole() {
  const check = (value, message) => { if (!value) throw new Error(message); };
  const tick = () => new Promise(resolve=>setTimeout(resolve,0));
  const dialog = id => document.getElementById(id);
  const buttonNamed = (root, label) => [...root.querySelectorAll('button')].find(b=>b.textContent===label);
  function change(control, value) { control.value=value; control.dispatchEvent(new Event('change',{bubbles:true})); }
  const requests = (url, method) => fixture.requests.filter(r=>r.url===url && r.method===method);
  const result = document.createElement('pre');
  result.id = 'admin-web-result';
  try {
    await refresh();
    const job = dialog('job-form');
    buttonNamed(dialog('all-jobs'),'新建任务').click();
    check(dialog('count-ready').textContent==='0' && !buttonNamed(dialog('all-jobs'),'下载安装包'),'expired job still downloadable or counted');
    check(job.elements.machine_id.value==='node-id' && job.elements.profile.value==='rocky-9','fresh draft did not use original machine and known ISO');
    change(job.elements.iso,'custom.iso');
    check(job.elements.profile.validity.valueMissing,'unknown ISO retained a previous job profile');
    change(job.elements.profile,'rocky-9');
    check(job.elements.profile.checkValidity(),'manual profile selection rejected');
    dialog('job-dialog').close();
    newJob('custom.iso');
    check(job.elements.profile.validity.valueMissing,'new unknown ISO defaulted to a job profile');
    dialog('job-dialog').close();

    const pxe = dialog('pxe-form');
    newPXE();
    change(pxe.elements.iso,'rocky-9.iso');
    check(pxe.elements.profile.value==='rocky-9','known PXE ISO missing suggestion');
    change(pxe.elements.iso,'custom.iso');
    check(pxe.elements.profile.validity.valueMissing,'unknown ISO retained a previous PXE profile');
    dialog('pxe-dialog').close();
    buttonNamed(dialog('pxe-table'),'修改入口').click();
    check(pxe.elements.username.value==='qaadmin' && pxe.elements.ssh_key.value==='ssh-ed25519 fixture','editing discarded account settings');
    check(!pxe.elements.password_hash.value && !pxe.elements.password_hash.required,'editing requires or exposes a stored hash');
    change(pxe.elements.iso,'custom.iso');
    check(pxe.elements.label.value==='QA menu','editing ISO overwrote the saved label');
    change(pxe.elements.profile,'rocky-9');
    pxe.requestSubmit();
    check(!requests('/api/pxe/entries/menu-id','PATCH').length,'edited a prepared binding without confirmation');
    pxe.elements.bindings_removed.checked=true;
    pxe.requestSubmit();
    await tick();
    const patch=requests('/api/pxe/entries/menu-id','PATCH')[0].body;
    check(patch.bindings_removed===true && patch.iso==='custom.iso' && patch.password_hash==='' && patch.ssh_key==='ssh-ed25519 fixture','incorrect prepared edit request');

    const retire=dialog('retire-pxe-form');
    buttonNamed(dialog('pxe-table'),'退役入口').click();
    retire.requestSubmit();
    check(!requests('/api/pxe/entries/menu-id','DELETE').length,'retired a prepared binding without confirmation');
    retire.elements.bindings_removed.checked=true;
    retire.requestSubmit();
    await tick();
    check(requests('/api/pxe/entries/menu-id','DELETE')[0].body.bindings_removed===true,'retirement confirmation lost');
    fixture.overview.pxe_entries[0].preparation=null;
    await refresh();
    buttonNamed(dialog('pxe-table'),'删除草稿').click();
    check(!retire.elements.bindings_removed.required,'draft removal requires an existing binding');
    retire.requestSubmit();
    await tick();
    check(requests('/api/pxe/entries/menu-id','DELETE')[1].body===undefined,'draft removal sent a binding confirmation');

    location.hash='operations';
    dialog('audit-release').click();
    await tick();
    window.pollOverview();
    await tick();
    const report=dialog('release-audit-entries');
    check(!report.hidden && report.textContent.includes('missing file: menu.cfg') && report.textContent.includes('rocky-9.iso'),'polling erased per-file audit failures');
    check(dialog('release-audit').textContent.includes('0/1') && dialog('release-audit').textContent.includes('controller-build'),'audit snapshot lost version or counts');
    check(!dialog('download-linux-manual') && !dialog('download-software-setup'),'retired .run download button still present in DOM');
    check(Boolean(dialog('download-linux-manual-deb')) && Boolean(dialog('download-linux-manual-rpm')) && Boolean(dialog('download-software-setup-deb')) && Boolean(dialog('download-software-setup-rpm')),'DEB/RPM download buttons missing');
    fixture.rejectAudit=true;
    dialog('audit-release').click();
    await tick();
    check(dialog('release-audit-status').textContent.includes('fixture audit unavailable') && !report.hidden && report.textContent.includes('menu.cfg'),'failed audit discarded the last completed result');

    location.hash='acceptance';
    await refreshAcceptance();
    const f=dialog('acceptance-form');
    check(!f.elements.release.value,'controller version used as a node observation');
    f.elements.entry_id.value='menu-id';
    f.elements.node.value='QA-NODE-A';
    f.elements.release.value='observed-build';
    f.elements.result.value='passed';
    f.elements.reports.value='report-a, report-b';
    f.elements.notes.value='observations for A';
    const checks=[...f.querySelectorAll('input[type=checkbox]')];
    check(checks.length===8,'acceptance checklist is incomplete');
    checks.forEach(box=>{box.checked=true;});
    window.pollOverview();
    await tick();
    check(f.elements.release.value==='observed-build','poll overwrote the entered version');
    fixture.rejectAcceptance=true;
    f.requestSubmit();
    await tick();
    check(f.elements.node.value==='QA-NODE-A' && f.elements.result.value==='passed' && checks.every(box=>box.checked),'failed save erased evidence');
    fixture.rejectAcceptance=false;
    f.requestSubmit();
    await tick();
    const record=requests('/api/acceptance','POST').at(-1).body;
    check(record.release==='observed-build' && record.reports.join(',')==='report-a,report-b' && Object.values(record.checks).every(Boolean),'posted evidence differs from the form');
    f.elements.node.value='QA-NODE-B';
    check(f.elements.result.value==='failed' && !f.elements.entry_id.value && !f.elements.release.value && !f.elements.notes.value && !f.elements.reports.value && checks.every(box=>!box.checked),'second node inherited acceptance evidence');
    result.textContent='PASS';
  } catch (error) {
    result.textContent=String(error.stack || error);
  }
  document.body.replaceChildren(result);
}

test('admin forms, expiration and polling use the shipped DOM and API contracts', () => {
  const repo=path.resolve(__dirname,'..');
  const web=path.join(repo,'internal','center','web');
  const scratch=path.join(repo,'.tmp-codex','tmp');
  fs.mkdirSync(scratch,{recursive:true});
  const temp=fs.mkdtempSync(path.join(scratch,'admin-web-'));
  try {
    const programDirs=[process.env.ProgramFiles,process.env['ProgramFiles(x86)']].filter(Boolean);
    const browser=process.env.CHROME_BIN || (process.platform==='win32' ? programDirs.flatMap(dir=>[
      path.join(dir,'Google','Chrome','Application','chrome.exe'),
      path.join(dir,'Microsoft','Edge','Application','msedge.exe'),
    ]).find(p=>fs.existsSync(p)) : 'google-chrome');
    assert.ok(browser,'Set CHROME_BIN to an installed Chrome or Edge executable');
    const app=fs.readFileSync(path.join(web,'app.js'),'utf8');
    const css=fs.readFileSync(path.join(web,'style.css'),'utf8');
    const html=fs.readFileSync(path.join(web,'index.html'),'utf8')
      .replace('<link rel="stylesheet" href="/style.css">',()=>`<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'"><style>${css}</style>`)
      .replace('<script src="/app.js" defer></script>',()=>`<script>(${installAPI})();</script><script>${app}</script><script>(${verifyConsole})();</script>`);
    const fixture=path.join(temp,'index.html');
    fs.writeFileSync(fixture,html);
    const browserEnv={...process.env,TEMP:temp,TMP:temp,TMPDIR:temp};
    for (const name of process.platform==='win32'?['APPDATA','LOCALAPPDATA']:['XDG_CONFIG_HOME','XDG_CACHE_HOME']) {
      browserEnv[name]=path.join(temp,name);
      fs.mkdirSync(browserEnv[name]);
    }
    const run=spawnSync(browser,['--headless','--disable-gpu','--disable-background-networking','--disable-component-update',
      '--disable-extensions','--disable-sync','--no-first-run','--no-default-browser-check','--host-resolver-rules=MAP * ~NOTFOUND',
      '--user-data-dir='+path.join(temp,'profile'),'--crash-dumps-dir='+temp,
      '--virtual-time-budget=3000','--dump-dom',pathToFileURL(fixture).href],
      {encoding:'utf8',windowsHide:true,timeout:30000,env:browserEnv});
    if (run.error) throw run.error;
    assert.equal(run.status,0,run.stderr);
    const output=run.stdout.match(/<pre id="admin-web-result">([\s\S]*?)<\/pre>/);
    assert.ok(output,'Browser did not complete the admin UI checks. '+run.stderr);
    assert.equal(output[1],'PASS');
  } finally {
    if (path.dirname(temp)===scratch) fs.rmSync(temp,{recursive:true,force:true,maxRetries:5,retryDelay:200});
  }
});
