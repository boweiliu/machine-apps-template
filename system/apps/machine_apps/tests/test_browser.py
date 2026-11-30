"""Rendered interaction checks against an isolated collector and fake shell."""
import copy
import re
import json
import threading

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server
from machine_apps import runner
from machine_apps.machines import Collector, Machine

pytestmark = [pytest.mark.browser, pytest.mark.timeout(120, func_only=False)]


def app(name, own="alpha", **extra):
    return {"name": name, "display_name": "Workspace" if name == "system_interface" else name.title(),
            "share_url": f"https://{name.replace('_', '-')}-{own}.example.test/", "is_running": True,
            "internal": name in ("system_interface", "hidden"), **extra}


@pytest.fixture
def served(tmp_path, monkeypatch):
    c = Collector(tmp_path)
    c._save_soon = lambda: None
    c.self_name = "alpha"
    for name, own in [("alpha", True), ("beta", False)]:
        m = Machine(id=name, name=name, is_self=own)
        c.machines[name] = m
        c._record(m, {"apps": [app(n, name) for n in ["notes", "chat", "hidden", "system_interface", "terminal", "browser", "files", "getting-started", "machine-apps"]]})
    monkeypatch.setattr(runner, "collector", c)
    server = make_server("127.0.0.1", 0, runner.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", c
    server.shutdown()
    thread.join(timeout=5)


# Fake shell installs AFTER app.js, as in the real page. A successful Open
# emits its actual shell message; new-tab must bypass the wrapped window.open.
SHELL = """
export function connectToShell() {
  window.open = (...args) => { window.wrapped.push(args); return null; };
  document.addEventListener('click', e => {
    const a = e.target.closest('a');
    if (a && !e.defaultPrevented) {
      e.preventDefault();
      parent.postMessage({type:'shell:open-link', link:a.href}, '*');
      window.shellLinks.push(a.href);
    }
  });
  window.shellReady = true;
  return {location() {}};
}
"""
SETUP = """
window.browserOpen=window.open;
window.nativeLinks=[]; window.wrapped=[]; window.shellLinks=[]; window.copied=[];
window.open = (...args) => { nativeLinks.push(args); return {opener:window}; };
Object.defineProperty(navigator, 'clipboard', {value:{writeText:async text => {copied.push(text);}}});
window.events = null;
window.EventSource = class {
  constructor(){ window.events=this; this.listeners={}; }
  addEventListener(name, cb){ this.listeners[name]=cb; }
  emit(name, data){ this.listeners[name]({data:JSON.stringify(data)}); }
};
"""


@pytest.fixture
def ui(module_browser, served):
    context = module_browser.new_context(viewport={"width": 1000, "height": 820})
    page = context.new_page()
    page.add_init_script(SETUP)
    page.route("**/_static/app_contract.js", lambda route: route.fulfill(body=SHELL, content_type="text/javascript"))
    page.route("**/_static/context_menu.js", lambda route: route.fulfill(body="export function installElementContextMenu(){}", content_type="text/javascript"))
    yield page, served[0], served[1]
    context.close()


def emit(page, name, data):
    page.evaluate("([name,data])=>window.events.emit(name,data)", [name, data])


def boot(ui, query="", cache=None):
    page, url, c = ui
    if cache is not None:
        page.add_init_script("localStorage.setItem('machine-apps-state-v1', " + json.dumps(json.dumps(cache)) + ");")
    page.goto(url + "/" + query)
    page.wait_for_function("window.events && window.shellReady")
    return page, c


def test_cached_paint_and_requested_machine_survives_live_arrival(ui):
    page, _, c = ui
    cache = c.snapshot()
    cache["machines"] = [m for m in cache["machines"] if m["self"]]
    page, c = boot(ui, "?machine=beta", cache)
    expect(page.locator('[data-app="notes"]')).to_be_visible()  # No event received yet.
    expect(page.locator('.mp-trigger')).to_contain_text("alpha")
    emit(page, "state", c.snapshot())
    expect(page.locator('.mp-trigger')).to_contain_text("beta")
    assert page.locator('[data-open-here]').count() == 0
    assert page.url.endswith("?machine=beta")
    # Changes are incremental; membership removes machines without a full reload.
    beta = copy.deepcopy(c.snapshot()["machines"][1])
    beta["apps"] = [{**beta["apps"][0], "display_name": "Updated Notes"}]
    emit(page, "machines", {"machines": [beta], "names": ["alpha", "beta"]})
    expect(page.locator('.app-name')).to_have_text(["Updated Notes"])
    emit(page, "machines", {"machines": [], "names": ["alpha"]})
    expect(page.locator('.mp-trigger')).to_contain_text("alpha")


def test_order_search_hidden_apps_and_copy(ui):
    page, c = boot(ui)
    emit(page, "state", c.snapshot())
    assert page.locator('.app-row').evaluate_all("els=>els.map(e=>e.dataset.app)") == [
        "system_interface", "notes", "machine-apps", "browser", "files", "terminal", "getting-started", "chat"]
    assert "https://" not in page.locator('#rows').inner_text()
    page.get_by_role('button', name='Show system (1)').click()
    expect(page.locator('[data-app="hidden"]')).to_be_visible()
    page.locator('#search').fill('notes')
    expect(page.locator('.app-row')).to_have_count(1)
    page.locator('[data-copy]').click()
    expect(page.locator('#toast')).to_have_text('Copied Notes link')
    assert page.evaluate('copied') == ['https://notes-alpha.example.test/']
    page.locator('#copy-all').click()
    page.wait_for_function('copied.length===2')
    assert page.evaluate('copied[1]') == 'Notes: https://notes-alpha.example.test/'
    page.locator('#search').fill('unmatched')
    expect(page.locator('#empty')).to_have_text('No apps match this search.')
    expect(page.locator('#copy-all')).to_be_hidden()
    page.locator('#search').fill('')
    page.get_by_role('button', name='Hide system').click()
    expect(page.locator('[data-app="system_interface"]')).to_be_visible()
    assert page.locator('#raw-link').get_attribute('href') == '/raw/alpha'


def test_picker_keyboard_steppers_and_refresh(ui):
    page, c = boot(ui)
    emit(page, 'state', c.snapshot())
    page.keyboard.press('m')
    expect(page.locator('[role=listbox]')).to_be_visible()
    page.keyboard.press('b')
    expect(page.locator('.mp-option.active')).to_contain_text('beta')
    with page.expect_response('**/api/machines/beta/check') as response:
        page.keyboard.press('Enter')
    assert response.value.status == 200 and c.machines['beta'].wake.is_set()
    expect(page.locator('[role=listbox]')).to_have_count(0)
    assert 'machine=beta' in page.url
    page.keyboard.press('m')
    page.keyboard.press('ArrowDown')
    page.keyboard.press('Enter')
    expect(page.locator('.mp-trigger')).to_contain_text('alpha')
    page.keyboard.press('m')
    page.keyboard.press('Escape')
    expect(page.locator('[role=listbox]')).to_have_count(0)
    page.get_by_role('button', name='Next machine').click()
    expect(page.locator('.mp-trigger')).to_contain_text('beta')
    page.get_by_role('button', name='Previous machine').click()
    expect(page.locator('.mp-trigger')).to_contain_text('alpha')


@pytest.mark.parametrize('studio', [False, True])
def test_local_open_native_new_tab_copy_and_remote_actions(ui, studio):
    page, _, c = ui
    if studio:
        page.add_init_script("Object.defineProperty(navigator,'userAgent',{value:'ImbueStudio/0.8.6 Electron/40'});")
    page, c = boot(ui)
    emit(page, 'state', c.snapshot())
    notes = page.locator('[data-app=notes]')
    notes.locator('[data-open-here]').click()
    assert page.evaluate('shellLinks') == ['https://notes-alpha.example.test/']
    notes.locator('[data-new-tab]').click()
    target = page.evaluate('nativeLinks[0][0]')
    assert target == ('https://machine-apps-beta.example.test/go?to=https%3A%2F%2Fnotes-alpha.example.test%2F' if studio else 'https://notes-alpha.example.test/')
    assert page.evaluate('wrapped') == []
    page.get_by_role('button', name='Next machine').click()
    assert page.locator('[data-open-here]').count() == 0
    notes.locator('[data-new-tab]').click()
    assert page.evaluate('nativeLinks[1][0]') == 'https://notes-beta.example.test/'
    notes.locator('[data-copy]').click()
    assert page.evaluate('copied') == ['https://notes-beta.example.test/']


@pytest.mark.parametrize('status', ['connecting', 'no_access', 'offline', 'error'])
def test_failure_notices_keep_last_known_apps(ui, status):
    page, c = boot(ui)
    state = c.snapshot()
    state['machines'][0]['status'] = status
    state['machines'][0]['detail'] = 'Fixture failure'
    emit(page, 'state', state)
    expect(page.locator('#notice')).to_be_visible()
    expect(page.locator('[data-app=notes]')).to_be_visible()
    emit(page, 'fresh', {'alpha': {'status':status, 'fetched_at':'2026-10-17T00:00:00Z'}})
    expect(page.locator('#freshness')).to_contain_text('updated')
    page.evaluate('window.events.onerror()')
    expect(page.locator('#freshness')).to_contain_text('Reconnecting')


@pytest.mark.parametrize('width', [320, 393, 1000])
def test_responsive_targets_picker_and_overflow(ui, width):
    page, c = boot(ui)
    page.set_viewport_size({'width':width,'height':820})
    state = c.snapshot()
    state['machines'][0]['name'] = state['self'] = 'alpha-' + 'long-machine-name-' * 5
    state['machines'][0]['apps'][0]['display_name'] = 'Very long app name ' * 20
    emit(page, 'state', state)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    for box in page.locator('#refresh, .mp-step, .open-button, .tab-button, .copy-button').all():
        rect = box.bounding_box()
        assert rect['width'] >= 44 and rect['height'] >= 44
    page.keyboard.press('m')
    expect(page.locator('[role=listbox]')).to_be_visible()
    rect = page.locator('[role=listbox]').bounding_box()
    if width <= 560:
        assert abs(rect['y'] + rect['height'] - 820) < 1
        expect(page.locator('.mp-trigger .mp-note')).to_be_hidden()
    else:
        assert rect['y'] < 200
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


@pytest.mark.parametrize('width', [320, 393])
@pytest.mark.parametrize('selection', ['url', 'saved'])
def test_mobile_refresh_reloads_and_recovers_live_updates(module_browser, served, width, selection):
    url, c = served
    cached = c.snapshot()
    cached['machines'][1]['status'] = 'offline'
    with module_browser.new_context(viewport={'width': width, 'height': 820},
                                    is_mobile=True, has_touch=True) as context:
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        # Seed once: a reload must use the state saved by the actual page.
        page.add_init_script('if (!localStorage.getItem("machine-apps-state-v1")) {'
                             'localStorage.setItem("machine-apps-state-v1", ' + json.dumps(json.dumps(cached)) + ');'
                             'localStorage.setItem("machine-apps-machine", "beta");}')
        page.route('**/_static/app_contract.js', lambda route: route.fulfill(
            body='export function connectToShell(){return {location(){}}}', content_type='text/javascript'))
        page.route('**/_static/context_menu.js', lambda route: route.fulfill(
            body='export function installElementContextMenu(){}', content_type='text/javascript'))
        # Use a real EventSource: the backend is unavailable on the first visit.
        page.route('**/api/events', lambda route: route.fulfill(status=503, body='Disconnected'))
        address = url + ('/?machine=beta' if selection == 'url' else '/')
        page.goto(address)
        expect(page.locator('#freshness')).to_contain_text('Reconnecting')
        expect(page.locator('.mp-trigger')).to_contain_text('beta')
        button = page.get_by_role('button', name='Refresh', exact=True)
        expect(button).to_be_visible()
        rect = button.bounding_box()
        assert rect['width'] >= 44 and rect['height'] >= 44
        assert 0 <= rect['x'] and rect['x'] + rect['width'] <= width
        assert rect['y'] + rect['height'] < 100
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        c._record(c.machines['beta'], {'apps': [app('notes', 'beta', display_name='Reconnected Notes')]})
        page.unroute('**/api/events')
        page.evaluate('window.beforeRefresh = true')
        with page.expect_navigation():
            button.tap()
        assert page.evaluate('window.beforeRefresh === undefined')
        assert page.url == address
        expect(page.locator('#freshness')).to_contain_text('Live')
        expect(page.locator('.mp-trigger')).to_contain_text('beta')
        expect(page.locator('[data-app=notes] .app-name')).to_have_text('Reconnected Notes')
        assert not errors


def test_empty_machine_and_cache_storage_failure(ui):
    page, c = boot(ui)
    state = c.snapshot()
    state['machines'][0]['apps'] = []
    page.evaluate("() => {Storage.prototype.setItem = () => {throw new Error('quota')};}")
    emit(page, 'state', state)
    expect(page.locator('#empty')).to_have_text('No apps on alpha yet.')
    expect(page.locator('#copy-all')).to_be_hidden()
    # Delayed storage failure does not interrupt later events.
    page.wait_for_timeout(350)
    emit(page, 'state', c.snapshot())
    expect(page.locator('[data-app=notes]')).to_be_visible()


def test_iframe_open_reaches_shell_and_native_new_tab_reaches_browser(ui):
    page, url, c = ui
    page.add_init_script("window.open = window.browserOpen;")
    page.route('**/fake-shell', lambda route: route.fulfill(content_type='text/html', body=
        '<script>window.messages=[];addEventListener("message",e=>messages.push(e.data));</script>'
        '<iframe src="/" style="width:100%;height:800px"></iframe>'))
    page.context.route('https://notes-alpha.example.test/', lambda route: route.fulfill(
        content_type='text/html', body='<h1>Notes opened in browser</h1>'))
    page.goto(url + '/fake-shell')
    frame = page.frames[1]
    frame.wait_for_function('window.events && window.shellReady')
    emit(frame, 'state', c.snapshot())
    notes = frame.locator('[data-app=notes]')
    notes.locator('[data-open-here]').click()
    page.wait_for_function('messages.some(m=>m.type==="shell:open-link")')
    assert page.evaluate('messages[0].link') == 'https://notes-alpha.example.test/'
    with page.expect_popup() as popup:
        notes.locator('[data-new-tab]').click()
    expect(popup.value.get_by_role('heading')).to_have_text('Notes opened in browser')
    assert popup.value.evaluate('window.opener === null')
    assert frame.evaluate('wrapped') == []
    popup.value.close()


# ---- the External tab: other people's Studio links, pasted in and kept ----

LINK = "https://sample-survey-review-abcd1234.aaaa1111aaaa1111aaaa1111aaaa1111.bbbb2222bbbb2222bbbb2222bbbb2222.us1.personal-imbue.com/"
SECOND = "https://notes-abcd1234.11111111111111111111111111111111.22222222222222222222222222222222.us1.personal-imbue.com/"


def paste(page, text, selector=None):
    """Deliver ``text`` as a paste, to the page or to one element (as a real paste would)."""
    page.evaluate("""([text, selector]) => {
      const data = new DataTransfer(); data.setData('text', text);
      const target = selector ? document.querySelector(selector) : document;
      target.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
    }""", [text, selector])


def test_a_pasted_link_is_saved_shown_and_kept(ui):
    page, c = boot(ui)
    expect(page.locator('#tab-machines')).to_have_attribute('aria-selected', 'true')
    expect(page.locator('#paste-form')).to_be_hidden()
    paste(page, f"Try this one: {LINK}")
    expect(page.locator('#tab-external')).to_have_attribute('aria-selected', 'true')
    expect(page.locator('.app-name')).to_have_text(['Sample Survey Review'])
    expect(page.locator('.app-note')).to_have_text(re.compile(r'Workspace aaaa1111 · added'))
    expect(page.locator('#toast')).to_have_text('Saved Sample Survey Review')
    expect(page.locator('#external-count')).to_have_text('1')
    expect(page.locator('#count')).to_have_text('1 link')
    assert 'tab=external' in page.url
    assert [row['link'] for row in c.externals.snapshot()['links']] == [LINK]
    assert page.locator('#raw-link').get_attribute('href') == '/external/raw'
    # The same link again, and text with no usable link, change nothing and say so.
    paste(page, LINK)
    expect(page.locator('#toast')).to_have_text('Already saved')
    paste(page, 'javascript https://')
    expect(page.locator('#toast')).to_have_text("Didn't find a web link in that")
    paste(page, 'just words, no link')  # not a link: left to the browser, nothing sent
    assert len(c.externals.snapshot()['links']) == 1 and page.locator('.app-row').count() == 1
    paste(page, f"{SECOND} and {LINK}")
    expect(page.locator('.app-name')).to_have_text(['Notes', 'Sample Survey Review'])


BARE = "system_interface-efgh5678.cccc3333cccc3333cccc3333cccc3333.dddd4444dddd4444dddd4444dddd4444.us1.personal-imbue.com"


@pytest.mark.parametrize("where", [None, '#paste-input'])
def test_an_address_bar_copy_without_https_is_saved(ui, where):
    page, c = boot(ui, '?tab=external')
    paste(page, BARE, where)
    expect(page.locator('.app-name')).to_have_text(['System Interface'])
    expect(page.locator('#toast')).to_have_text('Saved System Interface')
    assert [row['link'] for row in c.externals.snapshot()['links']] == [f"https://{BARE}/"]

def test_the_paste_box_saves_on_add_and_keeps_text_it_could_not_use(ui):
    page, c = boot(ui, '?tab=external')
    expect(page.locator('#paste-form')).to_be_visible()
    page.fill('#paste-input', 'not a link')
    page.get_by_role('button', name='Add').click()
    expect(page.locator('#toast')).to_have_text("Didn't find a web link in that")
    assert page.input_value('#paste-input') == 'not a link'
    page.fill('#paste-input', LINK)
    page.get_by_role('button', name='Add').click()
    expect(page.locator('#toast')).to_have_text('Saved Sample Survey Review')
    assert page.input_value('#paste-input') == ''
    paste(page, SECOND, '#paste-input')  # pasting into the box saves at once
    expect(page.locator('.app-row')).to_have_count(2)
    assert page.input_value('#paste-input') == ''
    # A paste into the search box is an ordinary paste.
    paste(page, 'https://elsewhere.example.com/', '#search')
    expect(page.locator('.app-row')).to_have_count(2)
    assert len(c.externals.snapshot()['links']) == 2


@pytest.mark.parametrize('studio', [False, True])
def test_saved_links_open_in_a_new_tab_and_copy(ui, studio):
    page, _, c = ui
    if studio:
        page.add_init_script("Object.defineProperty(navigator,'userAgent',{value:'ImbueStudio/0.8.6 Electron/40'});")
    page, c = boot(ui, '?tab=external')
    paste(page, LINK)
    expect(page.locator('.app-row')).to_have_count(1)
    page.get_by_role('link', name='Open Sample Survey Review in a new tab').click()
    # The link itself, never routed through another machine, and not through the workspace's own link handling.
    assert page.evaluate('nativeLinks') == [[LINK, '_blank']]
    assert page.evaluate('wrapped') == [] and page.evaluate('shellLinks') == []
    page.locator('[data-copy]').click()
    assert page.evaluate('copied') == [LINK]
    page.locator('#copy-all').click()
    page.wait_for_function('copied.length===2')
    assert page.evaluate('copied[1]') == f'Sample Survey Review: {LINK}'


def test_removing_a_link_can_be_undone_and_the_list_survives_a_reload(ui):
    page, c = boot(ui, '?tab=external')
    paste(page, f"{LINK} {SECOND}")
    expect(page.locator('.app-row')).to_have_count(2)
    page.get_by_role('button', name='Remove Notes').click()
    expect(page.locator('.app-name')).to_have_text(['Sample Survey Review'])
    expect(page.locator('#toast')).to_contain_text('Removed Notes')
    assert [row['link'] for row in c.externals.snapshot()['links']] == [LINK]
    page.locator('.toast-undo').click()
    expect(page.locator('.app-name')).to_have_text(['Notes', 'Sample Survey Review'])
    assert len(c.externals.snapshot()['links']) == 2
    # Reload: the page paints from what it saved before any live update arrives, on the same tab.
    page.reload()
    page.wait_for_function('window.events && window.shellReady')
    expect(page.locator('#tab-external')).to_have_attribute('aria-selected', 'true')
    expect(page.locator('.app-name')).to_have_text(['Notes', 'Sample Survey Review'])
    page.locator('#search').fill('survey')
    expect(page.locator('.app-name')).to_have_text(['Sample Survey Review'])
    page.locator('#search').fill('zzz')
    expect(page.locator('#empty')).to_have_text('No saved links match this search.')


def test_a_saved_link_can_be_renamed_kept_and_put_back(ui):
    page, c = boot(ui, '?tab=external')
    paste(page, f"{LINK} {SECOND}")
    expect(page.locator('.app-row')).to_have_count(2)
    page.get_by_role('button', name='Rename Sample Survey Review').click()
    box = page.locator('.rename-input')
    expect(box).to_be_focused()
    box.fill('team analytics box')
    box.press('Enter')
    expect(page.locator('.app-name')).to_have_text(['Notes', 'team analytics box'])
    expect(page.locator('#toast')).to_contain_text('Renamed to team analytics box')
    assert [row['display_name'] for row in c.externals.snapshot()['links']] == ['Notes', 'team analytics box']
    # Escape leaves the name as it was; a live update while typing keeps what was typed.
    page.get_by_role('button', name='Rename Notes').click()
    page.locator('.rename-input').fill('half typed')
    emit(page, 'externals', c.externals.snapshot())
    expect(page.locator('.rename-input')).to_have_value('half typed')
    page.locator('.rename-input').press('Escape')
    expect(page.locator('.app-name')).to_have_text(['Notes', 'team analytics box'])
    # The R key renames the picked row; clicking away saves; an empty name goes back to the one from the link.
    page.locator('#search').focus()
    page.keyboard.press('ArrowDown')
    page.keyboard.press('ArrowDown')
    page.keyboard.press('Escape')
    page.keyboard.press('r')
    page.locator('.rename-input').fill('')
    page.locator('#paste-input').click()
    expect(page.locator('.app-name')).to_have_text(['Notes', 'Sample Survey Review'])
    assert 'custom_name' not in c.externals.snapshot()['links'][1]
    # The name survives a reload, and an undone removal brings it back too.
    page.get_by_role('button', name='Rename Notes').click()
    page.locator('.rename-input').fill('My notes')
    page.locator('.rename-input').press('Enter')
    page.reload()
    page.wait_for_function('window.events && window.shellReady')
    expect(page.locator('.app-name')).to_have_text(['My notes', 'Sample Survey Review'])
    page.get_by_role('button', name='Remove My notes').click()
    page.locator('.toast-undo').click()
    page.wait_for_function("document.querySelector('.app-name')?.textContent === 'My notes'")
    assert c.externals.snapshot()['links'][0]['custom_name'] == 'My notes'


def test_live_updates_and_the_other_machine_being_unreachable(ui):
    page, c = boot(ui, '?tab=external')
    expect(page.locator('#empty')).to_contain_text('Nothing saved yet')
    row = {'id': 'abc', 'link': LINK, 'name': 'sample-survey-review', 'display_name': 'Sample Survey Review',
           'workspace': 'aaaa1111', 'added_at': '2026-10-17T00:00:00Z'}
    emit(page, 'externals', {'links': [row], 'master': {'name': 'master-box', 'status': 'ready', 'detail': ''}})
    expect(page.locator('.app-name')).to_have_text(['Sample Survey Review'])
    expect(page.locator('#external-notice')).to_be_hidden()
    emit(page, 'externals', {'links': [row], 'master': {'name': 'master-box', 'status': 'offline', 'detail': "Couldn't read the saved links from master-box."}})
    expect(page.locator('#external-notice')).to_contain_text("Couldn't read the saved links from master-box.")
    expect(page.locator('#external-notice')).to_contain_text('Showing the last copy')
    emit(page, 'state', {**c.snapshot(), 'externals': {'links': [], 'master': None}})
    expect(page.locator('.app-row')).to_have_count(0)
    expect(page.locator('#external-notice')).to_be_hidden()


def test_unsafe_addresses_in_a_saved_list_never_become_links(ui):
    page, c = boot(ui, '?tab=external')
    emit(page, 'externals', {'links': [{'id': 'x', 'link': 'javascript:alert(1)', 'name': 'x', 'display_name': '<img src=x onerror=alert(1)>', 'workspace': '', 'added_at': ''}], 'master': None})
    expect(page.locator('.app-row')).to_have_count(1)
    assert page.locator('.open-button').get_attribute('href') == '#'
    assert page.locator('.app-name').inner_text() == '<img src=x onerror=alert(1)>'
    assert page.locator('.app-row img').count() == 0


def test_keyboard_moves_between_the_tabs_and_opens_links(ui):
    page, c = boot(ui)
    emit(page, 'state', c.snapshot())
    page.keyboard.press('e')
    expect(page.locator('#tab-external')).to_have_attribute('aria-selected', 'true')
    paste(page, f"{LINK} {SECOND}")
    expect(page.locator('.app-row')).to_have_count(2)
    # Typing in the paste box is typing, not shortcuts.
    page.locator('#paste-input').click()
    page.keyboard.type('em')
    assert page.input_value('#paste-input') == 'em'
    expect(page.locator('#tab-external')).to_have_attribute('aria-selected', 'true')
    page.keyboard.press('Escape')
    page.keyboard.press('ArrowDown')
    page.keyboard.press('ArrowDown')
    page.keyboard.press('Enter')  # opens, it does not copy
    assert page.evaluate('nativeLinks') == [[LINK, '_blank']] and page.evaluate('copied') == []
    page.keyboard.press('c')
    assert page.evaluate('copied') == [LINK]
    page.keyboard.press('m')
    expect(page.locator('#tab-machines')).to_have_attribute('aria-selected', 'true')
    expect(page.locator('[role=listbox]')).to_be_visible()
    expect(page.locator('#paste-form')).to_be_hidden()
    assert 'tab=' not in page.url


@pytest.mark.parametrize('width', [320, 393, 1000])
def test_external_rows_fit_and_have_big_enough_targets(ui, width):
    page, c = boot(ui, '?tab=external')
    page.set_viewport_size({'width': width, 'height': 820})
    long_name = 'a-' * 40 + 'z'
    paste(page, f"https://{long_name}-abcd1234.{'3' * 32}.{'4' * 32}.us1.personal-imbue.com/ {SECOND}")
    expect(page.locator('.app-row')).to_have_count(2)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    for box in page.locator('.tab, .add-button, .open-button, .copy-button, [data-remove]').all():
        rect = box.bounding_box()
        assert rect['width'] >= 44 and rect['height'] >= 44, box.inner_html()


# ---- QR code button -------------------------------------------------------------

def qr_modules(page):
    """The dark squares of the drawn QR code, as one string (it changes with the link)."""
    return page.locator('#qr-code path').get_attribute('d')


def test_the_qr_button_shows_a_code_for_that_apps_link(ui):
    page, c = boot(ui)
    emit(page, 'state', c.snapshot())
    expect(page.locator('#qr-dialog')).to_be_hidden()
    page.locator('[data-app="notes"] [data-qr]').click()
    expect(page.locator('#qr-dialog')).to_be_visible()
    expect(page.locator('#qr-title')).to_have_text('Notes')
    expect(page.locator('#qr-link')).to_have_text('https://notes-alpha.example.test/')
    expect(page.locator('#qr-warn')).to_be_hidden()
    box = page.locator('#qr-code svg').bounding_box()
    assert 200 <= box['width'] <= 270 and abs(box['width'] - box['height']) < 1
    notes = qr_modules(page)
    assert notes and notes.startswith('M')
    # Escape closes it; another app gets a different code and its own link.
    page.keyboard.press('Escape')
    expect(page.locator('#qr-dialog')).to_be_hidden()
    page.locator('[data-app="machine-apps"] [data-qr]').click()
    expect(page.locator('#qr-link')).to_have_text('https://machine-apps-alpha.example.test/')
    assert qr_modules(page) != notes
    # The Close button and a click on the dimmed area both close it.
    page.get_by_role('button', name='Close', exact=True).click()
    expect(page.locator('#qr-dialog')).to_be_hidden()
    page.locator('[data-app="notes"] [data-qr]').click()
    page.mouse.click(5, 5)
    expect(page.locator('#qr-dialog')).to_be_hidden()
    # A remote machine's app works the same way.
    emit(page, 'state', c.snapshot())
    page.locator('.mp-trigger').click()
    page.get_by_role('option', name=re.compile('beta')).click()
    page.locator('[data-app="notes"] [data-qr]').click()
    expect(page.locator('#qr-link')).to_have_text('https://notes-beta.example.test/')


def test_the_qr_dialog_copies_the_link_and_warns_about_an_unshared_app(ui):
    page, c = boot(ui)
    state = c.snapshot()
    notes = next(a for a in state['machines'][0]['apps'] if a['name'] == 'notes')
    notes.update(shared=False, link='http://notes.localhost/')
    emit(page, 'state', state)
    page.locator('[data-app="notes"] [data-qr]').click()
    expect(page.locator('#qr-warn')).to_be_visible()
    page.get_by_role('button', name='Close', exact=True).click()
    page.locator('[data-app="machine-apps"] [data-qr]').click()
    expect(page.locator('#qr-warn')).to_be_hidden()
    page.get_by_role('button', name='Copy link').click()
    expect(page.locator('#qr-copy')).to_have_text('Copied')
    assert page.evaluate('copied') == ['https://machine-apps-alpha.example.test/']


def test_the_q_key_and_the_external_tab_open_the_qr_dialog(ui):
    page, c = boot(ui)
    emit(page, 'state', c.snapshot())
    page.keyboard.press('q')  # nothing picked yet
    expect(page.locator('#qr-dialog')).to_be_hidden()
    page.keyboard.press('ArrowDown')
    page.keyboard.press('q')
    expect(page.locator('#qr-dialog')).to_be_visible()
    expect(page.locator('#qr-title')).to_have_text('Workspace')
    page.keyboard.press('ArrowDown')  # arrows do nothing behind the dialog
    expect(page.locator('#qr-title')).to_have_text('Workspace')
    page.keyboard.press('Escape')
    page.keyboard.press('e')
    paste(page, f'{LINK} {SECOND}')
    expect(page.locator('.app-row')).to_have_count(2)
    page.locator('[data-link] [data-qr]').first.click()
    expect(page.locator('#qr-link')).to_have_text(SECOND)
    expect(page.locator('#qr-warn')).to_be_hidden()
    page.keyboard.press('Escape')
    expect(page.locator('#qr-dialog')).to_be_hidden()


@pytest.mark.parametrize('width', [320, 393])
@pytest.mark.parametrize('machine', ['alpha', 'beta'])
def test_the_qr_button_works_on_a_phone(module_browser, served, width, machine):
    url, c = served
    with module_browser.new_context(viewport={'width': width, 'height': 820}, is_mobile=True, has_touch=True) as context:
        page = context.new_page()
        page.route('**/_static/app_contract.js', lambda route: route.fulfill(
            body='export function connectToShell(){return {location(){}}}', content_type='text/javascript'))
        page.route('**/_static/context_menu.js', lambda route: route.fulfill(
            body='export function installElementContextMenu(){}', content_type='text/javascript'))
        page.add_init_script('localStorage.setItem("machine-apps-state-v1", ' + json.dumps(json.dumps(c.snapshot())) + ');')
        page.goto(url + '/?machine=' + machine)
        expect(page.locator('[data-app="notes"]')).to_be_visible()
        button = page.locator('[data-app="notes"] [data-qr]')
        expect(button).to_be_visible()
        box = button.bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert page.locator('[data-app="notes"] .app-name').bounding_box()['width'] >= 40
        button.tap()
        expect(page.locator('#qr-dialog')).to_be_visible()
        expect(page.locator('#qr-link')).to_have_text('https://notes-' + machine + '.example.test/')
        assert page.locator('#qr-code svg').bounding_box()['width'] > 200
