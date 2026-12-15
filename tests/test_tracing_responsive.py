"""Inspector layout with shipped assets, independent of collector availability.

This component regression uses fixture spans. Real mobile collector evidence is
recorded separately; these fixtures do not establish model or ingest behavior.
AC-PHX-OI-101.10: operation selection and inspector tabs remain usable on narrow screens.
"""
from pathlib import Path
import os

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def _tracing_chromium(request):
    channel = os.environ.get("CLAWMETRY_TEST_BROWSER_CHANNEL")
    if not channel:
        yield request.getfixturevalue("_shared_chromium")
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel, headless=True)
        yield browser
        browser.close()


@pytest.mark.parametrize("width", [390, 768, 1280])
def test_operations_and_all_inspector_tabs_remain_reachable(_tracing_chromium, width):
    css = (ROOT / "clawmetry/static/css/dashboard.css").read_text()
    template = (ROOT / "clawmetry/templates/tabs/tracing.html").read_text()
    template = template.replace('class="page"', 'class="page active"')
    script = (ROOT / "clawmetry/static/js/app.js").read_text()
    script = script[script.index("// ── Tracing tab (Phoenix/Arize-style)"):
                    script.index("// Entry point called by nav switchTab + loadAll bootstrap.")]
    context = _tracing_chromium.new_context(viewport={"width": width, "height": 900})
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">'
                         '<style>' + css + '</style><body style="padding:12px">' + template + '</body>')
        page.add_script_tag(content="""
          window._cmCurrentTab='tracing';
          function t(key, vars, fallback) { return fallback || key; }
          function escHtml(value) { var e=document.createElement('span');e.textContent=String(value);return e.innerHTML; }
          function escAttr(value) { return escHtml(value).replace(/"/g,'&quot;'); }
          function attrJsStr(value) { return escAttr(JSON.stringify(value)); }
        """ + script)
        page.evaluate("""() => {
          var spans = [
            {span_id:'root',name:'Support request',kind:'agent',start_ms:1000,duration_ms:100,tokens:120,status:'ok'},
            {span_id:'retrieve',parent_span_id:'root',name:'Search documentation',kind:'retrieval',start_ms:1001,duration_ms:5,status:'ok'},
            {span_id:'model',parent_span_id:'root',name:'Generate support answer',kind:'llm',model:'local-model',start_ms:1006,duration_ms:90,tokens:120,status:'ok'}
          ];
          window._traceData={source:'spans',trace_id:'layout',spans:spans};
          spans.forEach(function(s) {
            window._traceSpanCache[s.span_id]={
              input:[{role:'user',content:'How do I connect an application?'}],
              output:[{role:'assistant',content:'Use the documented endpoint.'}],
              attributes:{'retrieval.documents.0.document.id':'D13','retrieval.documents.0.document.content':'Documentation evidence'},
              events:[],links:[],source_metadata:{resource:{'service.name':'support-bot'},scope:{name:'example'}}
            };
          });
          document.getElementById('trace-detail').style.display='block';
          document.getElementById('trace-list').style.display='none';
          _traceRenderTreeGantt(spans,['root']);
        }""")
        tree, pane = page.locator("#trace-left").bounding_box(), page.locator("#trace-span-pane").bounding_box()
        if width <= 900:
            assert tree["width"] >= width - 80, "The operation tree must not collapse beside the inspector"
            assert pane["y"] >= tree["y"] + tree["height"], "Narrow screens need stacked panels"
        else:
            assert pane["x"] >= tree["x"] + tree["width"], "Desktop keeps its split layout"
        for operation in ("model", "retrieve"):
            page.locator('[data-span-id="' + operation + '"]').click(timeout=5000)
            assert page.locator("#span-tabs-bar button").count() == 8
            for name in ("chat", "inputs", "outputs", "attributes", "events", "documents", "links", "source"):
                button = page.locator('#span-tabs-bar [data-tab="' + name + '"]')
                button.click(timeout=5000)
                assert page.locator("#span-tab-content").inner_text().strip(), (operation, name)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (operation, name)
                bounds = button.bounding_box()
                assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width, name
        assert not errors
    finally:
        context.close()
