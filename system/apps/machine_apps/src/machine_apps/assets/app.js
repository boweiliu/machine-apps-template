(() => {
  const $ = (id) => document.getElementById(id);
  // The browser's own window.open, kept before the workspace's page script
  // (which loads after this file) wraps it. The workspace refuses to open
  // another machine's address inside this one, so those links go to a real tab.
  const openInNewTab = window.open.bind(window);
  const cacheKey = 'machine-apps-state-v1';
  const machineKey = 'machine-apps-machine';
  const systemKey = 'machine-apps-show-system';
  const externalKey = 'machine-apps-external-v1';
  const tabKey = 'machine-apps-tab';
  const statusText = {
    ready: 'Up to date',
    connecting: 'Connecting...',
    no_access: 'No access yet',
    offline: "Didn't answer",
    error: 'Problem',
  };

  // Everything the page knows: icons by hash, machines by name, in display order.
  let icons = {};
  let machines = new Map();
  let selfName = '';
  let selected = new URL(location.href).searchParams.get('machine') || localStorage.getItem(machineKey) || '';
  let showSystem = localStorage.getItem(systemKey) === '1';
  let query = '';
  let tab = initialTab();
  // Saved links from other workspaces (newest first), and the machine that keeps them when it is not this one.
  let externals = { links: [], master: null };
  let justAdded = new Set();
  // The saved link whose name is being typed over, and what has been typed so far (kept across redraws).
  let renaming = null;
  let cursor = -1;
  let visible = [];
  let live = false;
  let saveTimer = null;
  let toastTimer = null;

  function initialTab() {
    const params = new URL(location.href).searchParams;
    if (params.get('tab') === 'external') return 'external';
    if (params.get('machine')) return 'machines';
    return localStorage.getItem(tabKey) === 'external' ? 'external' : 'machines';
  }

  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));

  function ago(iso) {
    if (!iso) return '';
    const seconds = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
    if (seconds < 10) return 'just now';
    if (seconds < 60) return `${Math.round(seconds)}s ago`;
    if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
    if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
    return `${Math.round(seconds / 86400)} d ago`;
  }

  function applyState(state) {
    icons = { ...icons, ...(state.icons || {}) };
    machines = new Map((state.machines || []).map((machine) => [machine.name, machine]));
    selfName = state.self || thisMachine()?.name || selfName;
    if (state.externals) applyExternals(state.externals);
  }

  function applyExternals(update) {
    externals = { links: Array.isArray(update.links) ? update.links : [], master: update.master || null };
    try {
      localStorage.setItem(externalKey, JSON.stringify(externals.links));
    } catch {
      // Storage full or disabled: the live data still works.
    }
  }

  function loadExternalsCache() {
    try {
      const saved = JSON.parse(localStorage.getItem(externalKey) || 'null');
      if (Array.isArray(saved)) externals = { links: saved, master: null };
    } catch {
      // A damaged cache is ignored; the live data replaces it.
    }
  }

  function applyMachines(update) {
    icons = { ...icons, ...(update.icons || {}) };
    const changed = new Map((update.machines || []).map((machine) => [machine.name, machine]));
    // The server's order and membership win: a machine that stopped drops out.
    const names = update.names || [...machines.keys(), ...[...changed.keys()].filter((name) => !machines.has(name))];
    machines = new Map(names.filter((name) => changed.has(name) || machines.has(name))
      .map((name) => [name, changed.get(name) || machines.get(name)]));
    // This machine may have been renamed by its own shell; the page follows the flag.
    selfName = thisMachine()?.name || selfName;
  }

  function applyFreshness(update) {
    for (const [name, info] of Object.entries(update || {})) {
      const machine = machines.get(name);
      if (machine) Object.assign(machine, { fetched_at: info.fetched_at, status: info.status });
    }
  }

  function saveSoon() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      // Keep only the icons something still uses, so the cache cannot grow forever.
      const used = new Set([...machines.values()].flatMap((machine) => machine.apps.map((app) => app.icon)));
      const keptIcons = Object.fromEntries(Object.entries(icons).filter(([hash]) => used.has(hash)));
      try {
        localStorage.setItem(cacheKey, JSON.stringify({ self: selfName, icons: keptIcons, machines: [...machines.values()] }));
      } catch {
        // Storage full or disabled: the live data still works.
      }
    }, 300);
  }

  function loadCache() {
    try {
      const saved = JSON.parse(localStorage.getItem(cacheKey) || 'null');
      if (saved && Array.isArray(saved.machines)) applyState(saved);
    } catch {
      // A damaged cache is ignored; the live data replaces it.
    }
  }

  // The machine on screen: the one asked for, else this machine until the asked-for one is known.
  // Never overwrites the choice, so a machine named in the address survives the first paint.
  // "This machine" is found by its own flag, not by a remembered name, so a rename (or a
  // name Studio never told us) still lands the page on this machine.
  function thisMachine() {
    return [...machines.values()].find((machine) => machine.self) || machines.get(selfName) || null;
  }

  function currentMachine() {
    return machines.get(selected) || thisMachine() || machines.values().next().value;
  }

  // The workspace itself (the desktop) always shows, first; the apps every
  // machine ships with sink to the bottom, in this order; the user's own apps sit between.
  const workspaceApp = 'system_interface';
  const builtInLast = ['browser', 'files', 'terminal', 'getting-started', 'chat'];
  const isHiddenSystem = (app) => app.internal && app.name !== workspaceApp;

  function rank(app) {
    if (app.name === workspaceApp) return 0;
    const builtIn = builtInLast.indexOf(app.name);
    return builtIn < 0 ? 1 : 2 + builtIn;
  }

  function appsOf(machine) {
    return (machine?.apps || [])
      .filter((app) => showSystem || !isHiddenSystem(app))
      .map((app, index) => [app, index])
      .sort(([a, aIndex], [b, bIndex]) => rank(a) - rank(b) || aIndex - bIndex)
      .map(([app]) => app);
  }

  function machineDetail(machine) {
    if (machine.status === 'ready' || machine.apps.length) {
      const count = appsOf(machine).length;
      const apps = `${count} app${count === 1 ? '' : 's'}`;
      return machine.status === 'ready' ? apps : `${apps} · ${statusText[machine.status]}`;
    }
    return statusText[machine.status] || '';
  }

  function renderMachines() {
    const current = currentMachine();
    const picker = $('machines');
    picker.items = [...machines.values()].map((machine) => ({
      value: machine.name,
      label: machine.name,
      note: machine.self ? 'this machine' : '',
      status: machine.status,
      statusText: statusText[machine.status] || '',
      detail: machineDetail(machine),
    }));
    picker.value = current?.name || '';
  }

  function renderNotice(machine) {
    const notice = $('notice');
    if (!machine || machine.status === 'ready') {
      notice.hidden = true;
      return;
    }
    const known = machine.apps.length ? ` Showing what it had ${ago(machine.fetched_at)}.` : '';
    const text = {
      connecting: `Connecting to ${machine.name}...${known}`,
      no_access: `${machine.detail || `This machine isn't allowed to reach ${machine.name} yet.`} Ask in chat to allow access to ${machine.name}.`,
      offline: `${machine.detail || `${machine.name} didn't answer.`}${known} Trying again on its own.`,
      error: `${machine.detail || 'Something went wrong reading this machine.'}${known}`,
    }[machine.status] || machine.detail;
    notice.textContent = text;
    notice.className = `notice${machine.status === 'connecting' ? '' : ' problem'}`;
    notice.hidden = false;
  }

  function iconHtml(app) {
    const svg = app.icon && icons[app.icon];
    if (!svg) return `<span class="app-icon">${escapeHtml((app.display_name || app.name).slice(0, 1).toUpperCase())}</span>`;
    // Drawn as an image, so an icon from another machine can never run anything here.
    return `<span class="app-icon"><img alt="" width="40" height="40" src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}"></span>`;
  }

  const qrIcon = '<svg class="tab-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h2v2h-2zM18 14h2v2h-2zM14 18h2v2h-2zM18 18h2v2h-2z"/></svg>';
  const newTabIcon = '<svg class="tab-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M14 5h5v5M19 5l-8 8M17 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h4"/></svg>';

  function appNote(app) {
    return [
      app.shared ? '' : 'Not shared yet: only opens inside the workspace',
      app.is_running ? '' : 'Asleep',
      isHiddenSystem(app) ? 'System' : '',
      app.name === workspaceApp ? 'Your desktop' : '',
    ].filter(Boolean).join(' · ');
  }

  function renderRows() {
    if (tab === 'external') {
      renderExternalRows();
      return;
    }
    const machine = currentMachine();
    const all = appsOf(machine);
    const needle = query.trim().toLowerCase();
    visible = needle
      ? all.filter((app) => `${app.display_name} ${app.name} ${app.link}`.toLowerCase().includes(needle))
      : all;
    if (cursor >= visible.length) cursor = visible.length - 1;
    $('rows').innerHTML = visible.map((app, index) => `
      <div class="app-row${index === cursor ? ' selected' : ''}" role="listitem" data-app="${escapeHtml(app.name)}" data-index="${index}">
        ${iconHtml(app)}
        <div class="app-text">
          <span class="app-name">${escapeHtml(app.display_name || app.name)}</span>
          ${appNote(app) ? `<span class="app-note">${escapeHtml(appNote(app))}</span>` : ''}
        </div>
        <div class="app-actions">
          ${machine?.self ? `<a class="open-button" href="${escapeHtml(app.link)}" target="_blank" rel="noopener" data-open-here="${index}"
            aria-label="Open ${escapeHtml(app.display_name || app.name)} in this workspace" title="Open in this workspace">Open</a>` : ''}
          <button class="qr-button" type="button" data-qr="${index}"
            aria-label="Show QR code for ${escapeHtml(app.display_name || app.name)}" title="Show QR code">${qrIcon}</button>
          <a class="tab-button" href="${escapeHtml(app.link)}" target="_blank" rel="noopener" data-new-tab="${index}"
            aria-label="Open ${escapeHtml(app.display_name || app.name)} in a new tab" title="Open in a new tab">${newTabIcon}</a>
          <button class="copy-button" type="button" data-copy="${index}">Copy</button>
        </div>
      </div>`).join('');
    const hidden = (machine?.apps || []).filter(isHiddenSystem).length;
    $('count').textContent = machine ? `${visible.length} app${visible.length === 1 ? '' : 's'}` : '';
    $('toggle-system').hidden = !hidden;
    $('toggle-system').textContent = showSystem ? 'Hide system' : `Show system (${hidden})`;
    $('copy-all').hidden = !visible.length;
    const empty = $('empty');
    empty.hidden = Boolean(visible.length) || (machine && machine.status !== 'ready' && !machine.apps.length);
    empty.textContent = needle ? 'No apps match this search.' : machine ? `No apps on ${machine.name} yet.` : 'Loading machines...';
    $('raw-link').href = machine ? `/raw/${encodeURIComponent(machine.name)}` : '#';
    $('raw-link').textContent = 'View raw app list';
    renderNotice(machine);
  }

  // Only ever a plain web address in a link, whatever a saved list says.
  const safeHref = (link) => (/^https?:\/\//i.test(link) ? link : '#');

  function externalNote(link) {
    return [link.workspace ? `Workspace ${link.workspace}` : '', link.added_at ? `added ${ago(link.added_at)}` : ''].filter(Boolean).join(' · ');
  }

  const removeIcon = '<svg class="tab-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  const pencilIcon = '<svg class="rename-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4"/></svg>';

  function externalName(link, index) {
    if (renaming && renaming.id === link.id) {
      return `<input class="rename-input" type="text" maxlength="120" value="${escapeHtml(renaming.draft)}"
        placeholder="${escapeHtml(link.custom_name ? defaultName(link) : link.display_name || link.name)}"
        aria-label="New name for ${escapeHtml(link.display_name || link.name)}" data-rename-input="${index}">`;
    }
    return `<button class="app-name rename-name" type="button" data-rename="${index}"
      aria-label="Rename ${escapeHtml(link.display_name || link.name)}" title="Rename"><span class="rename-text">${escapeHtml(link.display_name || link.name)}</span>${pencilIcon}</button>`;
  }

  // What a renamed link would be called again with its own name cleared (read from its address, as the server does).
  function defaultName(link) {
    return link.workspace ? link.name.replace(/[-_]+/g, ' ').replace(/\b\w/g, (char) => char.toUpperCase()) : link.name;
  }

  function renderExternalRows() {
    const needle = query.trim().toLowerCase();
    const all = externals.links;
    visible = needle ? all.filter((link) => `${link.display_name} ${link.name} ${link.link}`.toLowerCase().includes(needle)) : all;
    if (cursor >= visible.length) cursor = visible.length - 1;
    $('rows').innerHTML = visible.map((link, index) => `
      <div class="app-row${index === cursor ? ' selected' : ''}${justAdded.has(link.id) ? ' just-added' : ''}" role="listitem" data-link="${escapeHtml(link.id)}" data-index="${index}">
        ${iconHtml({ name: link.name, display_name: link.display_name })}
        <div class="app-text">
          ${externalName(link, index)}
          <span class="app-note">${escapeHtml(externalNote(link))}</span>
        </div>
        <div class="app-actions">
          <a class="open-button" href="${escapeHtml(safeHref(link.link))}" target="_blank" rel="noopener" data-new-tab="${index}"
            aria-label="Open ${escapeHtml(link.display_name || link.name)} in a new tab" title="Open in a new tab">Open</a>
          <button class="copy-button" type="button" data-copy="${index}">Copy</button>
          <button class="qr-button" type="button" data-qr="${index}"
            aria-label="Show QR code for ${escapeHtml(link.display_name || link.name)}" title="Show QR code">${qrIcon}</button>
          <button class="tab-button" type="button" data-remove="${index}"
            aria-label="Remove ${escapeHtml(link.display_name || link.name)}" title="Remove from this list">${removeIcon}</button>
        </div>
      </div>`).join('');
    $('count').textContent = `${visible.length} link${visible.length === 1 ? '' : 's'}`;
    $('toggle-system').hidden = true;
    $('copy-all').hidden = !visible.length;
    const empty = $('empty');
    empty.hidden = Boolean(visible.length);
    empty.textContent = needle ? 'No saved links match this search.' : 'Nothing saved yet. Paste a Studio link above, or paste one anywhere on this page.';
    $('raw-link').href = '/external/raw';
    $('raw-link').textContent = 'View raw link list';
    renderExternalNotice();
    const input = $('rows').querySelector('[data-rename-input]');
    if (input && document.activeElement !== input) {
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  }

  function startRename(index) {
    const link = visible[index];
    if (!link) return;
    cursor = index;
    renaming = { id: link.id, draft: link.display_name || link.name };
    renderRows();
    $('rows').querySelector('[data-rename-input]')?.select();
  }

  function cancelRename() {
    if (!renaming) return;
    renaming = null;
    renderRows();
  }

  // Save the typed name; an empty one goes back to the name read from the link.
  async function finishRename() {
    if (!renaming) return;
    const { id, draft } = renaming;
    renaming = null;
    const link = externals.links.find((row) => row.id === id);
    const name = draft.trim();
    if (!link || name === (link.display_name || link.name)) { renderRows(); return; }
    try {
      const answer = await api('PATCH', `/api/externals/${encodeURIComponent(id)}`, { name });
      applyExternals({ links: answer.links, master: externals.master });
      render();
      toast(name ? `Renamed to ${answer.renamed.display_name}` : `Back to ${answer.renamed.display_name}`);
    } catch (error) {
      render();
      toast(error.message, { seconds: 5 });
    }
  }

  function renderExternalNotice() {
    const notice = $('external-notice');
    const master = externals.master;
    const trouble = master && !['ready', 'connecting'].includes(master.status);
    notice.hidden = !trouble;
    if (!trouble) return;
    notice.className = 'notice problem';
    notice.textContent = `${master.detail || `Couldn't reach ${master.name}.`} Showing the last copy; adding or removing links needs it.`;
  }

  function renderFreshness() {
    const machine = currentMachine();
    const freshness = $('freshness');
    if (tab === 'external') {
      freshness.classList.toggle('live', live);
      freshness.textContent = live ? 'Live' : 'Connecting...';
      return;
    }
    freshness.classList.toggle('live', live && machine?.status === 'ready');
    if (!live) freshness.textContent = machine?.fetched_at ? `Reconnecting · updated ${ago(machine.fetched_at)}` : 'Connecting...';
    else if (!machine?.fetched_at) freshness.textContent = statusText[machine?.status] || '';
    else freshness.textContent = `Live · updated ${ago(machine.fetched_at)}`;
  }

  const keyHints = {
    machines: '/ search · ↑↓ pick · Enter copy · O open · T new tab · Q QR code · ←→ or M machine · E external',
    external: '/ search · ↑↓ pick · Enter open · C copy · R rename · Q QR code · M machines · or just paste a link',
  };

  function renderTabs() {
    for (const button of document.querySelectorAll('[data-tab]')) {
      button.setAttribute('aria-selected', String(button.dataset.tab === tab));
    }
    const count = externals.links.length;
    $('external-count').textContent = count ? String(count) : '';
    $('external-count').hidden = !count;
    $('machines-only').hidden = tab !== 'machines';
    $('external-only').hidden = tab !== 'external';
    $('search').placeholder = tab === 'external' ? 'Search saved links' : 'Search apps';
    $('search').setAttribute('aria-label', $('search').placeholder);
    $('keys').textContent = keyHints[tab];
  }

  function render() {
    renderTabs();
    renderMachines();
    renderRows();
    renderFreshness();
  }

  function setTab(name) {
    if (name === tab) return;
    tab = name;
    cursor = -1;
    query = '';
    $('search').value = '';
    localStorage.setItem(tabKey, name);
    const url = new URL(location.href);
    if (name === 'external') url.searchParams.set('tab', 'external');
    else url.searchParams.delete('tab');
    history.replaceState(null, '', url);
    render();
  }

  function selectMachine(name) {
    if (!machines.has(name)) return;
    selected = name;
    cursor = -1;
    localStorage.setItem(machineKey, name);
    const url = new URL(location.href);
    if (name === selfName) url.searchParams.delete('machine');
    else url.searchParams.set('machine', name);
    history.replaceState(null, '', url);
    render();
    // Ask for a fresh read of the machine just picked; the cached list is already on screen.
    fetch(`/api/machines/${encodeURIComponent(name)}/check`, { method: 'POST' }).catch(() => {});
  }

  function stepMachine(delta) {
    $('machines').step(delta);
  }

  function toast(text, { undo = null, seconds = 1.8 } = {}) {
    const box = $('toast');
    box.textContent = text;
    if (undo) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'toast-undo';
      button.textContent = 'Undo';
      button.addEventListener('click', () => { box.hidden = true; undo(); });
      box.append(button);
    }
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, seconds * 1000);
  }

  async function api(method, url, body) {
    let response;
    try {
      response = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new Error("Couldn't reach Machine Apps. Try again in a moment.");
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (data.links) applyExternals({ links: data.links, master: externals.master });
      throw new Error(data.error || 'Something went wrong. Try again.');
    }
    return data;
  }

  // Save every web address in the text, show the list, and say what happened.
  async function addLinks(text) {
    setTab('external');
    try {
      const answer = await api('POST', '/api/externals', { text });
      const added = answer.added || [];
      applyExternals({ links: answer.links, master: externals.master });
      justAdded = new Set(added.map((link) => link.id));
      setTimeout(() => { justAdded = new Set(); renderRows(); }, 2500);
      cursor = -1;
      query = '';
      $('search').value = '';
      render();
      if (added.length === 1) toast(`Saved ${added[0].display_name}`);
      else if (added.length) toast(`Saved ${added.length} links`);
      else if ((answer.existing || []).length) toast('Already saved');
      else toast("Didn't find a web link in that", { seconds: 3 });
      return added.length > 0 || (answer.existing || []).length > 0;
    } catch (error) {
      toast(error.message, { seconds: 5 });
      return false;
    }
  }

  async function removeLink(index) {
    const link = visible[index];
    if (!link) return;
    try {
      const answer = await api('DELETE', `/api/externals/${encodeURIComponent(link.id)}`);
      applyExternals({ links: answer.links, master: externals.master });
      render();
      toast(`Removed ${link.display_name || link.name}`, { undo: () => restoreLink(link), seconds: 6 });
    } catch (error) {
      render();
      toast(error.message, { seconds: 5 });
    }
  }

  // Undo of a removal: save the link again, under the name it had.
  async function restoreLink(link) {
    if (!await addLinks(link.link) || !link.custom_name) return;
    try {
      const answer = await api('PATCH', `/api/externals/${encodeURIComponent(link.id)}`, { name: link.custom_name });
      applyExternals({ links: answer.links, master: externals.master });
      render();
    } catch (error) {
      toast(error.message, { seconds: 5 });
    }
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      const area = document.createElement('textarea');
      area.value = text;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.append(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return ok;
    }
  }

  async function copyApp(index) {
    const app = visible[index];
    if (!app) return;
    const ok = await copyText(app.link);
    const button = $('rows').querySelector(`[data-copy="${index}"]`);
    if (button && ok) {
      button.textContent = 'Copied';
      button.classList.add('copied');
      setTimeout(() => { button.textContent = 'Copy'; button.classList.remove('copied'); }, 1500);
    }
    toast(ok ? `Copied ${app.display_name || app.name} link` : "Couldn't copy; select the link and copy it by hand");
  }

  // Inside the Imbue Studio desktop app (its own name is in the browser signature).
  const inStudioApp = /\bImbueStudio\//.test(navigator.userAgent);

  // Where "new tab" sends the browser. The Studio app sends another machine's
  // address to the computer's own browser but opens this machine's own apps as
  // windows, so there this machine's app goes by way of Machine Apps on another
  // machine, which forwards straight on (its /go page).
  function newTabLink(app) {
    const machine = currentMachine();
    if (tab === 'external' || !inStudioApp || !machine?.self || !app.shared) return app.link;
    const relays = [...machines.values()]
      .filter((other) => !other.self)
      .sort((a, b) => (a.status === 'ready' ? 0 : 1) - (b.status === 'ready' ? 0 : 1))
      .map((other) => other.apps.find((candidate) => candidate.name === 'machine-apps' && candidate.shared))
      .filter(Boolean);
    if (!relays.length) return app.link;
    return `${new URL('go', relays[0].link).href}?to=${encodeURIComponent(app.link)}`;
  }

  function openAppInNewTab(app) {
    if (!app) return;
    // No 'noopener' feature: with it, window.open answers null even when the tab opened.
    const tab = openInNewTab(newTabLink(app), '_blank');
    // A null here is the Imbue Studio desktop app turning the tab away: it hands the
    // link to the workspace itself, which sends another machine's address to the
    // computer's own browser (and opens one of this machine's apps as a window).
    if (tab) tab.opener = null;
  }

  // The link as a QR code: drawn here from the link itself, so nothing about it leaves this page.
  function qrSvg(text) {
    const code = qrcode(0, 'M');
    code.addData(text);
    code.make();
    const count = code.getModuleCount();
    const quiet = 4;
    let cells = '';
    for (let row = 0; row < count; row += 1) {
      for (let col = 0; col < count; col += 1) {
        if (code.isDark(row, col)) cells += `M${col + quiet} ${row + quiet}h1v1h-1z`;
      }
    }
    const size = count + quiet * 2;
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${size} ${size}" shape-rendering="crispEdges" aria-hidden="true">`
      + `<rect width="${size}" height="${size}" fill="#fff"/><path d="${cells}" fill="#000"/></svg>`;
  }

  let qrUrl = '';

  function showQr(index) {
    const item = visible[index];
    if (!item) return;
    const url = tab === 'external' ? safeHref(item.link) : item.link;
    if (!url || url === '#') return;
    qrUrl = url;
    $('qr-title').textContent = item.display_name || item.name;
    $('qr-link').textContent = url;
    $('qr-warn').hidden = tab === 'external' || item.shared !== false;
    $('qr-copy').textContent = 'Copy link';
    try {
      $('qr-code').innerHTML = qrSvg(url);
    } catch {
      $('qr-code').textContent = 'This link is too long to fit in a QR code.';
    }
    const dialog = $('qr-dialog');
    if (!dialog.open) dialog.showModal();
  }

  function moveCursor(delta) {
    if (!visible.length) return;
    cursor = cursor < 0 ? (delta > 0 ? 0 : visible.length - 1) : Math.min(visible.length - 1, Math.max(0, cursor + delta));
    renderRows();
    $('rows').querySelector('.app-row.selected')?.scrollIntoView({ block: 'nearest' });
  }

  function connect() {
    const events = new EventSource('/api/events');
    events.addEventListener('state', (event) => {
      live = true;
      applyState(JSON.parse(event.data));
      saveSoon();
      render();
    });
    events.addEventListener('machines', (event) => {
      applyMachines(JSON.parse(event.data));
      saveSoon();
      render();
    });
    events.addEventListener('externals', (event) => {
      applyExternals(JSON.parse(event.data));
      render();
    });
    events.addEventListener('fresh', (event) => {
      live = true;
      applyFreshness(JSON.parse(event.data));
      renderFreshness();
    });
    events.onerror = () => {
      live = false;
      renderFreshness();
    };
  }

  // Reload even when the live stream is stuck after a backend reconnect.
  $('refresh').addEventListener('click', () => location.reload());
  $('machines').addEventListener('change', (event) => selectMachine(event.detail.value));
  $('rows').addEventListener('click', (event) => {
    const link = event.target.closest('[data-new-tab]');
    if (link) {
      // Handled here, before the workspace's link handling sees it (it skips a handled click).
      event.preventDefault();
      openAppInNewTab(visible[Number(link.dataset.newTab)]);
      return;
    }
    const qr = event.target.closest('[data-qr]');
    if (qr) {
      cursor = Number(qr.dataset.qr);
      showQr(cursor);
      renderRows();
      return;
    }
    const remove = event.target.closest('[data-remove]');
    if (remove) {
      removeLink(Number(remove.dataset.remove));
      return;
    }
    const rename = event.target.closest('[data-rename]');
    if (rename) {
      startRename(Number(rename.dataset.rename));
      return;
    }
    const button = event.target.closest('[data-copy]');
    if (button) {
      cursor = Number(button.dataset.copy);
      copyApp(cursor);
      renderRows();
    }
  });
  for (const button of document.querySelectorAll('[data-tab]')) {
    button.addEventListener('click', () => setTab(button.dataset.tab));
  }
  $('qr-close').addEventListener('click', () => $('qr-dialog').close());
  // A click on the dimmed area around the card closes it.
  $('qr-dialog').addEventListener('click', (event) => {
    if (event.target === $('qr-dialog')) $('qr-dialog').close();
  });
  $('qr-copy').addEventListener('click', async () => {
    // The page toast sits behind an open dialog, so the answer shows on the button.
    $('qr-copy').textContent = await copyText(qrUrl) ? 'Copied' : "Couldn't copy";
  });
  $('paste-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const text = $('paste-input').value;
    if (!text.trim()) return;
    if (await addLinks(text)) $('paste-input').value = '';
  });
  // A link pasted into the page (outside any text box) is saved at once; the paste box saves on paste too.
  document.addEventListener('paste', async (event) => {
    const field = event.target.closest?.('input, textarea');
    if (field && field !== $('paste-input')) return;
    const text = event.clipboardData?.getData('text') || '';
    // A full address, or a bare host as copied from an address bar (the server decides what it keeps).
    if (!/https?:\/\/|[\w-]+\.[\w-]+\.[a-z]{2,}/i.test(text)) return;
    event.preventDefault();
    if (await addLinks(text) && field) field.value = '';
  });
  $('rows').addEventListener('input', (event) => {
    if (renaming && event.target.matches('[data-rename-input]')) renaming.draft = event.target.value;
  });
  // Clicking away from the name box keeps what was typed.
  // Checked a moment later: a redraw replaces the box and puts the cursor straight back in the new one.
  $('rows').addEventListener('focusout', (event) => {
    if (!renaming || !event.target.matches('[data-rename-input]')) return;
    const id = renaming.id;
    setTimeout(() => {
      if (renaming?.id === id && !document.activeElement?.matches('[data-rename-input]')) finishRename();
    }, 0);
  });
  $('search').addEventListener('input', (event) => {
    query = event.target.value;
    cursor = query ? 0 : -1;
    renderRows();
  });
  $('toggle-system').addEventListener('click', () => {
    showSystem = !showSystem;
    localStorage.setItem(systemKey, showSystem ? '1' : '0');
    render();
  });
  $('copy-all').addEventListener('click', async () => {
    const text = visible.map((app) => `${app.display_name || app.name}: ${app.link}`).join('\n');
    toast(await copyText(text) ? `Copied ${visible.length} links` : "Couldn't copy");
  });
  document.addEventListener('keydown', (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey || $('machines').isOpen || $('qr-dialog').open) return;
    if (event.target === $('paste-input')) {
      if (event.key === 'Escape') $('paste-input').blur();
      return;
    }
    if (event.target.matches?.('[data-rename-input]')) {
      if (event.key === 'Enter') { event.preventDefault(); finishRename(); }
      if (event.key === 'Escape') { event.preventDefault(); cancelRename(); }
      return;
    }
    const inSearch = event.target === $('search');
    if (event.key === 'ArrowDown') { event.preventDefault(); moveCursor(1); return; }
    if (event.key === 'ArrowUp') { event.preventDefault(); moveCursor(-1); return; }
    if (event.key === 'Enter' && cursor >= 0 && !event.target.closest('button, a')) {
      event.preventDefault();
      if (tab === 'external') openAppInNewTab(visible[cursor]);
      else copyApp(cursor);
      return;
    }
    if (event.key === 'Escape') {
      if (inSearch && query) { $('search').value = ''; query = ''; renderRows(); }
      $('search').blur();
      return;
    }
    if (inSearch) return;
    if (event.key === '/') { event.preventDefault(); $('search').focus(); return; }
    if (event.key === 'e') { event.preventDefault(); setTab('external'); return; }
    if (event.key === 'm') {
      event.preventDefault();
      setTab('machines');
      $('machines').openList();
      return;
    }
    if (event.key === 'q' && cursor >= 0) { showQr(cursor); return; }
    if (tab === 'external') {
      if (event.key === 'c' && cursor >= 0) copyApp(cursor);
      if (event.key === 't' && cursor >= 0) openAppInNewTab(visible[cursor]);
      if (event.key === 'r' && cursor >= 0) { event.preventDefault(); startRename(cursor); }
      return;
    }
    if (event.key === 'ArrowRight' || event.key === ']') { event.preventDefault(); stepMachine(1); return; }
    if (event.key === 'ArrowLeft' || event.key === '[') { event.preventDefault(); stepMachine(-1); return; }
    if (event.key === 'c' && cursor >= 0) copyApp(cursor);
    if (event.key === 't' && cursor >= 0) openAppInNewTab(visible[cursor]);
    if (event.key === 'o' && cursor >= 0) $('rows').querySelector(`[data-open-here="${cursor}"]`)?.click();
  });

  loadCache();
  loadExternalsCache();
  render();
  connect();
  setInterval(renderFreshness, 5000);
})();
