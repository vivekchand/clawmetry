"""Shipped Quality forms against explicit unit API fixtures, not ingest evidence.

AC-PHX-FD-101.10: Served UI assets show safe scoped forms and explicit confirmation.
Operator persistence and hosted encrypted-read evidence are separate gates.
AC-PHX-FOR-101.5: Producer choices reuse bounded metadata from existing list reads.
AC-PHX-FOR-101.6: Required choices, omitted revisions and mixed-backend forms are safe.
AC-PHX-FOR-101.7: Scoped, inert label/basis/actor/history and unavailable-state display.
"""
import json
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]

@pytest.fixture(scope='session', autouse=True)
def server():
    yield None

@pytest.fixture(scope='module')
def quality_browser(request):
    channel = os.environ.get('CLAWMETRY_TEST_BROWSER_CHANNEL')
    if not channel:
        yield request.getfixturevalue('_shared_chromium')
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel, headless=True)
        yield browser
        browser.close()

@pytest.mark.parametrize('width', [390, 1280])
def test_quality_forms_preview_confirm_and_preserve_versions(quality_browser, width):
    # AC-PHX-FD UI: bootstrap, scoped forms, immutable versions and explicit erasure.
    html = (ROOT / 'clawmetry/templates/tabs/evals.html').read_text()
    html = re.sub(r'{#.*?#}', '', html, flags=re.S)
    html = html[:html.index('<link rel="stylesheet"')]
    css = (ROOT / 'clawmetry/static/css/quality-workspace.css').read_text()
    js = (ROOT / 'clawmetry/static/js/quality-workspace.js').read_text()
    context = quality_browser.new_context(viewport={'width': width, 'height': 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, calls = [], []
    page.on('pageerror', lambda error: errors.append(str(error)))
    row = {'id': 'dataset-fixture', 'revision': 1, 'etag': '"dataset-1"', 'state': 'active',
           'expires_at': 2000000000, 'actor': 'local OS account',
           'payload': {'name': '<img src=x onerror=alert(1)>', 'members': {}, 'splits': {}}}
    created = False
    failed_save = False
    example = {'id': 'example-fixture', 'revision': 1, 'state': 'active', 'etag': '"example-1"',
               'payload': {'input': 'fixture source', 'metadata': {}, 'splits': []}}

    def route(request_route):
        nonlocal created, failed_save
        request = request_route.request
        from urllib.parse import urlparse, parse_qs
        url = urlparse(request.url)
        if url.path == '/':
            request_route.fulfill(content_type='text/html', body='<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>'+css+'</style>'+html+'<script>'+js+'</script>')
            return
        calls.append({'path': url.path, 'method': request.method, 'body': request.post_data_json if request.post_data else None, 'headers': request.headers})
        if url.path == '/api/quality/session':
            result = {'actor': 'fixture owner', 'generation': 'fixture-generation'}
        else:
            assert parse_qs(url.query)['app_id'] == ['support-bot']
            if request.method != 'GET':
                assert len(request.headers['idempotency-key']) >= 16
            tail = url.path.removeprefix('/api/quality/')
            if tail == 'datasets':
                if request.method == 'POST':
                    created = True
                    row['payload']['name'] = request.post_data_json['name']
                    result = row
                else:
                    result = {'items': [row] if created else [], 'next_cursor': None}
            elif tail == 'annotation-configs':
                result = {'items': [], 'next_cursor': None}
            elif tail == 'feedback':
                result = {'items': [], 'next_cursor': None}
            elif tail == 'datasets/dataset-fixture':
                result = {'dataset': row.copy(), 'version': row['revision']}
            elif tail.endswith('/examples'):
                if request.method == 'POST':
                    if not failed_save:
                        failed_save = True
                        request_route.fulfill(status=502,content_type='application/json',body=json.dumps({'message':'The collector response was interrupted. Retry this draft.'}))
                        return
                    assert request.headers['if-match'] == row['etag']
                    example['payload'] = request.post_data_json
                    row['revision'] += 1
                    row['etag'] = '"dataset-2"'
                    row['payload']['members'] = {example['id']: 1}
                    result = {**example, 'dataset_etag': row['etag']}
                else:
                    result = {'items': [example] if row['payload']['members'] else [], 'version': row['revision']}
            elif tail.endswith('/erasure/preview'):
                result = {'preview_token': 'fixture-preview', 'expires_at': 2000000000,
                          'preview': {'id': row['id'], 'managed_local_revisions': 2, 'downloads_recalled': False}}
            elif tail.endswith('/erasure/commit'):
                assert request.post_data_json == {'preview_token': 'fixture-preview', 'confirmation': True}
                created = False
                result = {'id': 'erasure-fixture', 'state': 'pending'}
            elif tail == 'erasures/erasure-fixture':
                result = {'state': 'pending', 'downloads_recalled': False}
            else:
                raise AssertionError(tail)
        request_route.fulfill(content_type='application/json', body=json.dumps({'protocol': 'quality-review/1', **result}))

    page.route('**/*', route)
    try:
        page.goto('http://127.0.0.1:8917/#quality-bootstrap=fixture-owner-nonce')
        expect(page.locator('#qw-status')).to_contain_text('Local review session ready')
        assert 'fixture-owner-nonce' not in page.url
        assert calls[0]['body'] == {'nonce': 'fixture-owner-nonce'}
        page.locator('#qw-controls input[name=app]').fill('support-bot')
        page.get_by_role('button', name='Open review workspace', exact=True).click()
        form = page.get_by_role('heading', name='Create dataset', exact=True).locator('..')
        form.locator('input[name=name]').fill('<img src=x onerror=alert(1)>')
        form.get_by_role('button', name='Create dataset', exact=True).click()
        expect(page.locator('#qw-dataset h3')).to_contain_text('Version 1')
        assert page.locator('#qw-dataset img').count() == 0
        form = page.get_by_role('heading', name='Add manual example', exact=True).locator('..')
        form.locator('textarea[name=input]').fill('"fixture question"')
        form.get_by_role('button', name='Save example version', exact=True).click()
        expect(page.locator('#qw-status')).to_contain_text('Retry this draft')
        assert form.locator('textarea[name=input]').input_value() == '"fixture question"'
        form.get_by_role('button', name='Save example version', exact=True).click()
        saves = [c for c in calls if c['path'].endswith('/examples') and c['method'] == 'POST']
        assert len(saves) == 2
        assert saves[0]['headers']['idempotency-key'] == saves[1]['headers']['idempotency-key']
        expect(page.locator('#qw-dataset h3')).to_contain_text('Version 2')
        # Dataset erasure is separate from example removal and always reviewed.
        erase = page.locator('#qw-dataset > details')
        erase.locator('summary').click()
        erase.locator('input[name=reason]').fill('Fixture cleanup')
        erase.get_by_role('button', name='Review affected copies').click()
        expect(page.locator('#qw-preview pre')).to_contain_text('managed_local_revisions')
        page.get_by_role('button', name='Permanently erase reviewed copies').click()
        assert not any(c['path'].endswith('/erasure/commit') for c in calls)
        page.locator('#qw-preview input[type=checkbox]').check()
        page.get_by_role('button', name='Permanently erase reviewed copies').click()
        expect(page.locator('#qw-body')).to_contain_text('pending')
        assert sum(c['path'].endswith('/erasure/commit') for c in calls) == 1
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert not errors
        page.evaluate('CMQualityExpire()')
        expect(page.locator('#qw-status')).to_contain_text('expired or was erased')
        assert page.locator('#qw-body').inner_text() == ''
    finally:
        context.close()


def _workspace_page(browser, handler, hosted=False, session_error=None, nonce=False, after_exchange=False):
    """Explicit isolated component fixtures. No collector or source claims."""
    html = (ROOT / 'clawmetry/templates/tabs/evals.html').read_text()
    html = re.sub(r'{#.*?#}', '', html, flags=re.S).split('<link rel="stylesheet"')[0]
    script = (ROOT / 'clawmetry/static/js/quality-workspace.js').read_text()
    context = browser.new_context()
    page = context.new_page()
    page.set_default_timeout(3000)
    def route(r):
        if r.request.url.split('?')[0] == 'http://127.0.0.1:8917/':
            r.fulfill(content_type='text/html', body=html+('<script>window.CLOUD_MODE=true;window.readSignals=[];window.CMQualityRead=function(path,args){return new Promise(function(resolve,reject){readSignals.push(args.signal);if(args.signal)args.signal.addEventListener("abort",function(){reject(Error("aborted"));});});};</script>' if hosted else '')+'<script>window.fixtureRuntime="support-bot";function _cmRuntimeFilter(){return fixtureRuntime;}</script><script>'+script+'</script>')
        elif '/api/quality/session' in r.request.url:
            if session_error is not None and not (after_exchange and r.request.method=='POST'):r.fulfill(status=402,json=session_error)
            else:r.fulfill(json={'actor':'fixture-owner'})
        else:
            handler(r)
    page.route('**/*', route)
    page.goto('http://127.0.0.1:8917/'+('#quality-bootstrap=fixture-one-use-nonce' if nonce else ''))
    if session_error is None:expect(page.locator('#qw-status')).to_contain_text('Author reviews on your local machine' if hosted else 'Local review session ready')
    return context, page


@pytest.mark.parametrize('phase', ['get', 'preview', 'mutation'])
@pytest.mark.parametrize('identity', ['runtime', 'node', 'account', 'key'])
def test_scope_switch_cancels_pending_consumers_and_detaches_actions(quality_browser, phase, identity):
    held = []
    armed = phase == 'get'
    def handler(r):
        path = r.request.url.split('?')[0]
        hold = (phase == 'get' and path.endswith('/datasets') and r.request.method == 'GET'
                or phase == 'preview' and path.endswith('/sources/preview')
                or phase == 'mutation' and path.endswith('/datasets') and r.request.method == 'POST')
        if armed and hold:
            held.append(r)
        else:
            r.fulfill(json={'items': [], 'next_cursor': None})
    context, page = _workspace_page(quality_browser, handler)
    try:
        page.get_by_role('button', name='Use selected application').click()
        if phase == 'preview':
            page.evaluate("window._traceData={trace_id:'fixture-trace'};window._traceActiveSpanId='fixture-span';CMQuality.fromTrace('span')")
            expect(page.get_by_role('heading', name='Review selected work')).to_be_visible()
            armed = True
            page.get_by_role('button', name='Preview source and ownership binding').click()
        elif phase == 'mutation':
            form = page.get_by_role('heading', name='Create dataset', exact=True).locator('..')
            form.locator('input[name=name]').fill('Uncommitted old-scope draft')
            armed = True
            form.get_by_role('button', name='Create dataset', exact=True).click()
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(10)
        assert held
        page.evaluate("""identity => {
          if(identity==='runtime')fixtureRuntime='other-app';
          if(identity==='node')window.CLOUD_NODE_ID='other-node';
          if(identity==='account')window.CLOUD_TOKEN='other-account';
          if(identity==='key')localStorage.setItem('cm-enc-key--','rotated-key');
          CMQualityContextChanged();
        }""", identity)
        expect(page.locator('#qw-status')).to_contain_text('key changed')
        assert page.locator('#qw-body').inner_text() == ''
        assert page.locator('#qw-preview').inner_text() == ''
        assert page.locator('#quality-workspace[aria-busy]').count() == 0
        for r in held:
            r.fulfill(json={'items':[{'id':'old-scope-secret','payload':{'name':'old-scope-secret'}}],
                            'preview_token':'stale-preview','expires_at':2000000000,'preview':{'secret':'old-scope-secret'}})
        page.wait_for_timeout(30)
        assert 'old-scope-secret' not in page.locator('#quality-workspace').inner_text()
        assert page.get_by_role('button', name='Confirm reviewed action').count() == 0
    finally:
        context.close()


def test_stalled_mutation_times_out_and_retry_keeps_draft_and_key(quality_browser):
    keys, held = [], []
    def handler(r):
        if r.request.method == 'POST':
            keys.append(r.request.headers['idempotency-key'])
            if len(keys) == 1:
                held.append(r)
                return
            r.fulfill(status=503,json={'message':'Fixture retry reached collector.'})
        else:
            r.fulfill(json={'items':[]})
    context, page = _workspace_page(quality_browser, handler)
    try:
        page.clock.install()
        page.get_by_role('button',name='Use selected application').click()
        form = page.get_by_role('heading',name='Create dataset',exact=True).locator('..')
        form.locator('input[name=name]').fill('Retained draft')
        form.get_by_role('button',name='Create dataset',exact=True).click()
        page.clock.fast_forward(15001)
        expect(page.locator('#qw-status')).to_contain_text('timed out')
        assert form.locator('input[name=name]').input_value() == 'Retained draft'
        expect(form.get_by_role('button',name='Create dataset',exact=True)).to_be_enabled()
        form.get_by_role('button',name='Create dataset',exact=True).click()
        expect(page.locator('#qw-status')).to_contain_text('Fixture retry reached')
        assert len(keys) == 2 and keys[0] == keys[1]
    finally:
        context.close()


def test_all_three_list_cursors_advance_once_and_terminal_controls_disappear(quality_browser):
    from urllib.parse import urlparse, parse_qs
    cursors = []
    def handler(r):
        url = urlparse(r.request.url)
        kind = url.path.rsplit('/',1)[1]
        cursor = parse_qs(url.query).get('cursor',['first'])[0]
        cursors.append((kind,cursor))
        index = {'first':1,'page2':2,'page3':3}[cursor]
        row={'id':kind+str(index),'revision':1,'state':'active','etag':'"1"','payload':{'name':kind+str(index),'labels':['yes']}}
        r.fulfill(json={'items':[row],'next_cursor': 'page'+str(index+1) if index<3 else None})
    context, page = _workspace_page(quality_browser, handler)
    try:
        page.get_by_role('button',name='Use selected application').click()
        for label in ('More datasets','More configurations','More feedback'):
            page.get_by_role('button',name=label,exact=True).click()
            page.get_by_role('button',name=label,exact=True).click()
            expect(page.get_by_role('button',name=label,exact=True)).to_have_count(0)
        assert all(cursors.count((kind,cursor))==1 for kind in ('datasets','annotation-configs','feedback') for cursor in ('first','page2','page3'))
        assert page.get_by_role('heading',name='Saved feedback',exact=True).count()==1
        assert page.locator('summary').filter(has_text='feedback3').count()==1
    finally:
        context.close()


@pytest.mark.parametrize('evidence,expected', [
    ({'attributes':{'gen_ai.conversation.id':42,'session.id':'fallback'}},'fallback'),
    ({'attributes':{'gen_ai.conversation.id':'[WITHHELD]','conversation.id':'explicit'}},'explicit'),
    ({'attributes':{'traceloop.association.properties.thread_id':'thread'}},'thread'),
    ({'conversation_id':'scalar','conversation_source':'resource:session.id'},'scalar'),
    ({'session_id':'app:trace:derived'},None),
])
def test_conversation_handoff_uses_only_valid_explicit_evidence(quality_browser,evidence,expected):
    def handler(r):r.fulfill(json={'items':[]})
    context,page=_workspace_page(quality_browser,handler)
    try:
        page.evaluate("""span => {window._traceData={trace_id:'fixture'};window._traceActiveSpanId='s';window._traceSpanCache={s:span};CMQuality.fromTrace('session');}""",evidence)
        if expected:
            expect(page.locator('#qw-body')).to_contain_text('"conversation_id": "'+expected+'"')
        else:
            expect(page.locator('#qw-status')).to_contain_text('no recorded conversation identity')
            assert page.get_by_role('heading',name='Review selected work').count()==0
    finally:
        context.close()


@pytest.mark.parametrize('cancel', ['context', 'deadline'])
def test_hosted_read_consumers_receive_and_abort_the_signal(quality_browser, cancel):
    context,page=_workspace_page(quality_browser,lambda route:route.fulfill(json={}),hosted=True)
    try:
        page.clock.install()
        page.get_by_role('button',name='Use selected application').click()
        assert page.evaluate('readSignals.length===3 && readSignals.every(s=>s instanceof AbortSignal && !s.aborted)')
        if cancel=='context':
            page.evaluate("window.CLOUD_NODE_ID='changed';CMQualityContextChanged()")
        else:
            page.clock.fast_forward(15001)
            assert page.evaluate('readSignals.every(s=>!s.aborted)')
            page.clock.fast_forward(60000)
            expect(page.locator('#qw-status')).to_contain_text('This machine did not answer')
        assert page.evaluate('readSignals.every(s=>s.aborted)')
        assert page.locator('#qw-body').inner_text()==''
        assert page.locator('#quality-workspace[aria-busy]').count()==0
    finally:
        context.close()


def _render_actual_header(version='0.12.999', url_for=None):
    import ast
    from jinja2 import Environment
    module = ast.parse((ROOT / 'dashboard.py').read_text())
    source = next(ast.literal_eval(node.value) for node in module.body
                  if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'DASHBOARD_HTML' for t in node.targets))
    start = source.index('<div class="nav">')
    end = source.index("{% include 'partials/banners.html' %}", start)
    return Environment(autoescape=True).from_string(source[start:end]).render(legacy_nav=False, v2_enabled=False, version=version,
        url_for=url_for or (lambda endpoint, **args: '/static/' + args.get('filename', '')))


@pytest.mark.parametrize('width', [390, 768, 1280, 1920])
def test_actual_header_and_trial_controls_fit_with_full_dashboard_css(quality_browser, width):
    """Source-extracted header and real pill renderer; billing data are UI fixtures."""
    header = _render_actual_header()
    css = (ROOT / 'clawmetry/static/css/dashboard.css').read_text()
    trial = (ROOT / 'clawmetry/static/js/trial-pill.js').read_text()
    offer = (ROOT / 'clawmetry/static/js/trial-offer.js').read_text()
    context = quality_browser.new_context(viewport={'width': width, 'height': 1000})
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    def route(r):
        if r.request.url == 'http://127.0.0.1:8917/':
            r.fulfill(content_type='text/html', body='<!doctype html><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>'+css+'</style><body data-theme="dark">'+header+'''<script>
              window.profileClicks=0;function cmProfileToggle(){profileClicks++;}
              function _cmOnGlobalRuntimeChange(select){window.selectedRuntime=select.value;}
              document.getElementById('cm-global-runtime-wrap').style.display='flex';
              document.getElementById('cm-global-runtime').innerHTML='<option value="app">clawmetry-support-bot (OpenTelemetry)</option><option value="other">Other application</option>';
              document.getElementById('cloud-connected-badge').style.display='block';
              document.getElementById('sync-toggle-btn').style.display='flex';
              document.getElementById('sync-toggle-label').textContent='Synced';
              document.getElementById('alerts-bell-btn').style.display='none';
            </script><script>'''+offer+'</script><script>'+trial+'</script>')
        elif r.request.url.endswith('/api/trial/status'):
            r.fulfill(json={'tier':'trial', 'days_until_expiry':51, 'expired':False})
        elif r.request.url.endswith('/api/paywall/event'):
            r.fulfill(json={'ok':True})
        else:
            r.fulfill(status=204,body='')
    page.route('**/*', route)
    try:
        page.goto('http://127.0.0.1:8917/')
        expect(page.locator('#cm-trial-pill-slot')).to_contain_text('51 days')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), page.evaluate('({width:innerWidth,scrollWidth:document.documentElement.scrollWidth})')
        for selector in ('#cm-global-runtime', '#cm-trial-pill-btn', '#cm-profile-btn'):
            box = page.locator(selector).bounding_box()
            assert box['x'] >= 0 and box['x'] + box['width'] <= width
            assert box['height'] >= 44 and box['width'] >= 44
        assert page.locator('#cm-global-runtime').input_value() == 'app'
        page.locator('#cm-global-runtime').select_option('other')
        assert page.evaluate('selectedRuntime') == 'other'
        page.locator('#cm-profile-btn').click()
        assert page.evaluate('profileClicks') == 1
        page.locator('#cm-trial-pill-btn').click()
        expect(page.locator('#cm-upgrade-modal')).to_be_visible()
        assert not errors
    finally:
        context.close()


@pytest.mark.parametrize('bad_message',[None,{},[],42,False,''])
def test_verified_session_entitlement_failure_has_plan_action_without_internal_keys(quality_browser,bad_message):
    body={'error':'upgrade_required','feature':'eval_suite'}
    if bad_message is not None:body['message']=bad_message
    context,page=_workspace_page(quality_browser,lambda route:route.fulfill(status=402,json=body))
    try:
        page.get_by_role('button',name='Use selected application').click()
        expect(page.locator('#qw-status')).to_contain_text('Check your plan and license in Settings.')
        text=page.locator('#qw-status').inner_text()
        assert 'upgrade_required' not in text and 'eval_suite' not in text and '[object Object]' not in text
    finally:context.close()


@pytest.mark.parametrize('nonce',[False,True])
def test_bootstrap_entitlement_failure_identifies_plan_instead_of_local_authority(quality_browser,nonce):
    context,page=_workspace_page(quality_browser,lambda route:route.fulfill(json={}),
        session_error={'error':'upgrade_required','feature':'eval_suite','message':{}},nonce=nonce)
    try:
        expect(page.locator('#qw-status')).to_contain_text('Check your plan and license in Settings.')
        text=page.locator('#qw-status').inner_text()
        assert 'setup link' not in text and 'upgrade_required' not in text and '[object Object]' not in text
        assert page.locator('#qw-authority').inner_text()==''
    finally:context.close()


@pytest.mark.parametrize('status',[402,503])
def test_valid_server_message_is_preserved_and_other_error_keys_stay_private(quality_browser,status):
    context,page=_workspace_page(quality_browser,lambda route:route.fulfill(status=status,
        json={'error':'internal_transport_key','message':'The collector is restarting. Try again shortly.'}))
    try:
        page.get_by_role('button',name='Use selected application').click()
        expect(page.locator('#qw-status')).to_have_text('The collector is restarting. Try again shortly.')
    finally:context.close()


def test_generic_collector_error_uses_human_fallback_for_nonstring_message(quality_browser):
    context,page=_workspace_page(quality_browser,lambda route:route.fulfill(status=503,
        json={'error':'internal_transport_key','message':['not a sentence']}))
    try:
        page.get_by_role('button',name='Use selected application').click()
        expect(page.locator('#qw-status')).to_contain_text('Check its connection and try again.')
        assert 'internal_transport_key' not in page.locator('#qw-status').inner_text()
    finally:context.close()



def test_scope_lookup_entitlement_failure_after_exchange_does_not_claim_ready(quality_browser):
    context,page=_workspace_page(quality_browser,lambda route:route.fulfill(json={}),
        session_error={'error':'upgrade_required','feature':'eval_suite'},nonce=True,after_exchange=True)
    try:
        expect(page.locator('#qw-status')).to_contain_text('Check your plan and license in Settings.')
        assert 'session ready' not in page.locator('#qw-status').inner_text()
        assert page.locator('#qw-authority').inner_text()==''
    finally:context.close()



def test_source_header_fixture_escapes_supplied_version_and_url_variables(quality_browser):
    unsafe_version='<img id="unsafe-version" src=x onerror="window.fixtureUnsafe=true">'
    unsafe_url='/static/logo.svg" data-injected-url="true'
    header=_render_actual_header(version=unsafe_version,url_for=lambda *args,**kwargs:unsafe_url)
    context=quality_browser.new_context()
    page=context.new_page()
    page.route('**/*',lambda route:route.fulfill(status=204,body=''))
    try:
        page.set_content('<!doctype html><meta charset="UTF-8">'+header)
        assert page.locator('#unsafe-version').count()==0
        assert page.locator('[data-injected-url]').count()==0
        expect(page.locator('#version-badge')).to_have_text('v'+unsafe_version)
        assert page.locator('.nav h1 img').get_attribute('src')==unsafe_url
        assert page.evaluate('window.fixtureUnsafe') is None
    finally:context.close()

# Origin fixtures are UNIT declarations, not real Human or evaluator evidence.
PRODUCER_DESCRIPTOR={'schema':'owner-declared/1','source_kinds':['human','code','llm','agent','decision'],
                     'create_default':'human','update_omission':'preserve','attribution':'owner-declared'}


@pytest.fixture
def producer_workspace(quality_browser):
    from contextlib import contextmanager
    from copy import deepcopy
    from urllib.parse import urlparse
    @contextmanager
    def opened(*,descriptor=PRODUCER_DESCRIPTOR,rows=None,width=1280,fail_save=False,hosted=False):
        html=(ROOT/'clawmetry/templates/tabs/evals.html').read_text()
        html=re.sub(r'{#.*?#}','',html,flags=re.S);html=html[:html.index('<link rel="stylesheet"')]
        css=(ROOT/'clawmetry/static/css/quality-workspace.css').read_text()
        js=(ROOT/'clawmetry/static/js/quality-workspace.js').read_text()
        context=quality_browser.new_context(viewport={'width':width,'height':1000});page=context.new_page();page.set_default_timeout(3000)
        state={'rows':deepcopy(rows or []),'history':deepcopy(rows or []),'calls':[],'errors':[],'failed':False}
        config={'id':'config-unit','revision':1,'payload':{'name':'UNIT score','score_min':0,'score_max':1,'labels':[]}}
        def result(tail):
            value={'items':[config] if tail=='annotation-configs' else state['rows'] if tail=='feedback' else state['history'] if tail.startswith('feedback/') else [],'next_cursor':None}
            if tail.startswith('feedback') and descriptor is not None:value['feedback_producer']=descriptor
            return value
        def route(r):
            req=r.request;path=urlparse(req.url).path;tail=path.removeprefix('/api/quality/')
            if path=='/':
                prelude='window._cmRuntimeFilter=function(){return "support-bot";};window._traceData={trace_id:"UNIT-trace"};window._traceActiveSpanId="UNIT-span";'
                if hosted:
                    payload={x:result(x) for x in ('datasets','annotation-configs','feedback','feedback/feedback-unit-1')}
                    prelude+='window.CLOUD_MODE=true;window.CMQualityRead=async function(path){return '+json.dumps(payload).replace('<','\\u003c')+'[path];};'
                r.fulfill(content_type='text/html',body='<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>'+css+'</style>'+html+'<script>'+prelude+js+'</script>');return
            packet={'method':req.method,'path':tail,'body':req.post_data_json if req.post_data else None,'headers':req.headers};state['calls'].append(packet)
            if tail=='session':value={'actor':'UNIT local OS account'}
            elif req.method=='GET':value=result(tail)
            elif tail=='feedback' or tail.startswith('feedback/'):
                if fail_save and not state['failed']:
                    state['failed']=True;r.fulfill(status=502,content_type='application/json',body=json.dumps({'message':'The UNIT response was interrupted. Retry this draft.'}));return
                body=packet['body'];old=state['rows'][0] if tail!='feedback' else None
                payload=dict(old['payload']) if old else {};payload.update(body)
                if 'source_kind' in body:payload['source_kind_attribution']='owner-declared'
                elif not old:payload.update(source_kind='human',source_kind_attribution='legacy-default')
                value={'id':old['id'] if old else 'feedback-unit-1','revision':old['revision']+1 if old else 1,'state':'active','etag':'"UNIT-2"','actor':'UNIT local OS account','payload':payload}
                state['rows']=[value];state['history'].append(deepcopy(value))
            else:raise AssertionError(tail)
            r.fulfill(content_type='application/json',body=json.dumps({'protocol':'quality-review/1',**value}))
        page.on('pageerror',lambda error:state['errors'].append(str(error)));page.route('**/*',route)
        try:
            page.goto('http://127.0.0.1:8917/'+('#evals' if hosted else '#quality-bootstrap=UNIT-producer'))
            if not hosted:expect(page.locator('#qw-status')).to_contain_text('Local review session ready')
            page.evaluate("window.CMQuality.fromTrace('span')")
            expect(page.get_by_role('heading',name='Saved feedback',exact=True)).to_be_visible()
            yield page,state
            assert not state['errors']
        finally:context.close()
    return opened


def producer_row(kind='agent',basis='owner-declared'):
    payload={'target':{'kind':'span','trace_id':'UNIT-trace','span_id':'UNIT-span'},'config_id':'config-unit','config_revision':1,'score':0,'source_kind':kind,'provenance':'local OS account'}
    if basis is not None:payload['source_kind_attribution']=basis
    return {'id':'feedback-unit-1','revision':1,'state':'active','etag':'"UNIT-1"','actor':'UNIT OS account','payload':payload}


@pytest.mark.parametrize('kind',['human','code','llm','agent','decision'])
def test_producer_create_requires_explicit_choice_without_new_requests(producer_workspace,kind):
    # AC-PHX-FOR-101.1/.5/.6: existing list metadata supplies a real form choice.
    with producer_workspace(width=390) as (page,state):
        form=page.get_by_role('heading',name='Record verdict',exact=True).locator('..')
        selector=form.locator('select[name=source_kind]');expect(selector).to_be_visible()
        assert selector.input_value()==''
        assert set(selector.locator('option').evaluate_all('(xs)=>xs.map(x=>x.value)'))=={'','human','code','llm','agent','decision'}
        form.locator('input[name=score]').fill('0');form.get_by_role('button',name='Save verdict',exact=True).click()
        assert not [x for x in state['calls'] if x['method']=='POST' and x['path']=='feedback']
        selector.select_option(kind)
        before=[x for x in state['calls'] if x['method']=='GET' and x['path']!='session']
        assert len(before)==3
        form.get_by_role('button',name='Save verdict',exact=True).click()
        expect(page.locator('summary').filter(has_text='feedback-unit-1')).to_be_visible()
        saves=[x for x in state['calls'] if x['method']=='POST' and x['path']=='feedback']
        assert len(saves)==1 and saves[0]['body']['source_kind']==kind
        assert not any(x['path']=='capabilities' for x in state['calls'])
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


@pytest.mark.parametrize('descriptor',[None,{},dict(PRODUCER_DESCRIPTOR,schema='future/9'),dict(PRODUCER_DESCRIPTOR,source_kinds=['human','agent','agent']),dict(PRODUCER_DESCRIPTOR,source_kinds=['human','external'])])
def test_legacy_or_invalid_producer_capability_never_sends_new_field(producer_workspace,descriptor):
    # AC-PHX-FOR-101.6: old108 accepts Human legacy body, not unsupported fields.
    with producer_workspace(descriptor=descriptor) as (page,state):
        form=page.get_by_role('heading',name='Record verdict',exact=True).locator('..')
        selector=form.locator('select[name=source_kind]');expect(selector).to_be_visible()
        assert set(selector.locator('option').evaluate_all('(xs)=>xs.map(x=>x.value)'))=={'','human'}
        selector.select_option('human');form.locator('input[name=score]').fill('0')
        form.get_by_role('button',name='Save verdict',exact=True).click()
        expect(page.locator('summary').filter(has_text='feedback-unit-1')).to_be_visible()
        body=next(x['body'] for x in state['calls'] if x['method']=='POST' and x['path']=='feedback')
        assert 'source_kind' not in body and 'source_kind_attribution' not in body


@pytest.mark.parametrize('kind,basis',[('human',None),('human','legacy-default'),('agent','owner-declared'),('llm','owner-declared')])
def test_revision_keep_recorded_omits_kind_and_explicit_reaffirmation_sends_it(producer_workspace,kind,basis):
    # AC-PHX-FOR-101.2/.3/.6: editing a score is not a new producer declaration.
    with producer_workspace(rows=[producer_row(kind,basis)]) as (page,state):
        page.locator('summary').filter(has_text='feedback-unit-1').click()
        form=page.get_by_role('heading',name='Revise verdict',exact=True).locator('..')
        selector=form.locator('select[name=source_kind]');expect(selector).to_have_value('')
        expect(selector.locator('option:checked')).to_have_text('Keep recorded producer')
        form.locator('input[name=score]').fill('1');form.locator('input[name=reason]').fill('UNIT score-only edit')
        form.get_by_role('button',name='Save verdict',exact=True).click()
        expect(page.locator('summary').filter(has_text='feedback-unit-1')).to_contain_text('Revision 2')
        assert 'source_kind' not in next(x['body'] for x in state['calls'] if x['method']=='PATCH')
        page.locator('summary').filter(has_text='feedback-unit-1').click()
        form=page.get_by_role('heading',name='Revise verdict',exact=True).locator('..')
        form.locator('select[name=source_kind]').select_option(kind);form.locator('input[name=reason]').fill('UNIT explicit reaffirmation')
        form.get_by_role('button',name='Save verdict',exact=True).click()
        expect(page.locator('summary').filter(has_text='feedback-unit-1')).to_contain_text('Revision 3')
        assert [x for x in state['calls'] if x['method']=='PATCH'][-1]['body']['source_kind']==kind


@pytest.mark.parametrize('kind',['agent','llm','code','decision','<img src=x onerror=alert(1)>',None])
def test_legacy_backend_cannot_silently_relabel_nonhuman_revision(producer_workspace,kind):
    # AC-PHX-FOR-101.6/.7: missing capabilities must not enable an unsafe edit.
    with producer_workspace(descriptor=None,rows=[producer_row(kind,None)]) as (page,state):
        page.locator('summary').filter(has_text='feedback-unit-1').click()
        assert page.get_by_role('heading',name='Revise verdict',exact=True).count()==0
        expect(page.get_by_text('Upgrade the collector before revising this producer label.',exact=True)).to_be_visible()
        assert page.locator('#qw-body img').count()==0
        assert not [x for x in state['calls'] if x['method']=='PATCH']


@pytest.mark.parametrize('changed',[False,True])
def test_producer_uncertain_retry_keeps_or_replaces_request_key(producer_workspace,changed):
    # AC-PHX-FOR-101.6: producer changes are part of the durable draft identity.
    with producer_workspace(fail_save=True) as (page,state):
        form=page.get_by_role('heading',name='Record verdict',exact=True).locator('..')
        form.locator('select[name=source_kind]').select_option('agent');form.locator('input[name=score]').fill('0')
        form.get_by_role('button',name='Save verdict',exact=True).click()
        expect(page.locator('#qw-status')).to_contain_text('Retry this draft')
        if changed:form.locator('select[name=source_kind]').select_option('code')
        form.get_by_role('button',name='Save verdict',exact=True).click()
        expect(page.locator('summary').filter(has_text='feedback-unit-1')).to_be_visible()
        saves=[x for x in state['calls'] if x['method']=='POST' and x['path']=='feedback']
        assert len(saves)==2 and (saves[0]['headers']['idempotency-key']!=saves[1]['headers']['idempotency-key']) is changed
        assert saves[1]['body']['source_kind']==('code' if changed else 'agent')


@pytest.mark.parametrize('width',[390,768,1280])
def test_producer_control_is_keyboard_accessible_and_has_44px_target(producer_workspace,width):
    # AC-PHX-FOR-101.6/.7: new controls fit narrow and desktop viewports.
    with producer_workspace(width=width) as (page,state):
        form=page.get_by_role('heading',name='Record verdict',exact=True).locator('..')
        control=form.locator('select[name=source_kind]');control.focus()
        expect(control).to_be_focused();assert control.bounding_box()['height']>=44
        # Native select type-ahead works on Darwin and Linux without form submit.
        page.keyboard.press('h')
        assert control.input_value() in PRODUCER_DESCRIPTOR['source_kinds']
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


@pytest.mark.parametrize('kind,basis',[({'toString':{}},'owner-declared'),(['human'],'owner-declared'),('human',None),('decision','owner-declared')])
def test_producer_history_separates_label_basis_and_actor_without_html(producer_workspace,kind,basis):
    # AC-PHX-FOR-101.7/.8: malformed labels are unknown and never execute.
    row=producer_row(kind,basis);row['actor']='<img src=x onerror=alert(1)> UNIT actor';row['payload']['provenance']='UNIT local OS account'
    with producer_workspace(rows=[row],hosted=True,width=390) as (page,state):
        page.locator('summary').filter(has_text='feedback-unit-1').click()
        label=page.get_by_text('Recorded producer: '+({'human':'Human','decision':'Decision'}.get(kind) if isinstance(kind,str) else 'Unknown label'),exact=True)
        expect(label).to_be_visible()
        expect(page.get_by_text('Recorded actor: '+row['actor'],exact=True)).to_be_visible()
        page.get_by_role('button',name='Read verdict history',exact=True).click()
        expect(page.locator('.qw-history')).to_be_visible()
        expect(page.locator('.qw-history').get_by_text('Recorded producer:',exact=False)).to_be_visible()
        expect(page.locator('.qw-history').get_by_text('Recorded provenance: UNIT local OS account',exact=True)).to_be_visible()
        assert page.locator('#qw-body img').count()==0 and page.locator('select[name=source_kind]').count()==0
        assert not [x for x in state['calls'] if x['method']!='GET']
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_unavailable_producer_is_not_reported_as_missing_declaration(producer_workspace):
    # AC-PHX-FOR-101.7: privacy/erasure unavailability is not a legacy assertion.
    row={'id':'feedback-unit-1','revision':1,'state':'unavailable'}
    with producer_workspace(rows=[row],hosted=True) as (page,state):
        page.locator('summary').filter(has_text='feedback-unit-1').click()
        expect(page.get_by_text('Producer details are unavailable.',exact=True)).to_be_visible()
        assert page.get_by_text('Legacy or unverified label. No explicit producer declaration was recorded.',exact=True).count()==0
