"""Pages: every tab as an app of its own in the shell (--pages)."""

from types import SimpleNamespace

import gradio as gr
import pytest
from fastapi.testclient import TestClient
from gradio.routes import App

from modules.utils import pages


@pytest.fixture(autouse=True)
def clean_pages(monkeypatch):
    monkeypatch.setattr(pages, '_components', {})
    monkeypatch.setattr(pages, '_handed', {})
    monkeypatch.setattr(pages, '_optional', {})
    monkeypatch.setattr(pages, 'ENABLED', True)


def _page(name, count):
    with gr.Blocks() as demo:
        boxes = [gr.Textbox() for _ in range(count)]
        pages.receive(name, boxes)
    return demo, boxes


def _app():
    """An app of two pages, each with a box and an event."""
    with gr.Blocks() as demo:
        pass
    boxes = {}
    for name in ('one', 'two'):
        with demo.route(name.title(), name):
            boxes[name] = gr.Textbox(label=name)
            boxes[name].change(lambda x: x, boxes[name], boxes[name])
    return demo, boxes


def test_a_page_handed_nothing_is_left_alone():
    _page('txt2img', 3)

    assert pages.taken('txt2img') == [gr.skip()] * 3


def test_hand_over_only_fills_the_given_components():
    _, boxes = _page('img2img', 3)

    pages.hand_over('img2img', [boxes[2], boxes[0]], ['third', 'first'])

    assert pages.taken('img2img') == ['first', gr.skip(), 'third']


def test_what_is_handed_over_is_taken_once():
    _, boxes = _page('img2img', 2)
    pages.hand_over('img2img', boxes, ['a', 'b'])
    pages.taken('img2img')

    assert pages.taken('img2img') == [gr.skip()] * 2


def test_hand_over_refuses_a_component_of_another_page():
    _page('img2img', 1)
    with gr.Blocks():
        stranger = gr.Textbox()

    with pytest.raises(ValueError):
        pages.hand_over('img2img', [stranger], ['x'])


def test_single_component_takes_its_bare_value():
    _, boxes = _page('upscale', 1)
    pages.hand_over('upscale', boxes, ['image.png'])

    assert pages.taken('upscale') == 'image.png'


def test_values_are_handed_per_user():
    _, boxes = _page('txt2img', 1)
    ann = SimpleNamespace(username='ann')
    pages.hand_over('txt2img', boxes, ['hers'], ann)

    assert pages.taken('txt2img') == gr.skip()
    assert pages.taken('txt2img', ann) == 'hers'


def test_a_page_receives_once():
    _page('txt2img', 1)
    with pytest.raises(ValueError), gr.Blocks():
        pages.receive('txt2img', [gr.Textbox()])


def test_receive_adds_the_button_the_shell_clicks():
    demo, _ = _page('txt2img', 2)
    classes = [
        cls for block in demo.blocks.values()
        for cls in (getattr(block, 'elem_classes', None) or [])
    ]
    assert 'page-receive' in classes


def test_with_tabs_the_app_takes_for_its_tabs(monkeypatch):
    monkeypatch.setattr(pages, 'ENABLED', False)
    demo, boxes = _page('txt2img', 2)

    assert not any(
        isinstance(block, gr.Button) for block in demo.blocks.values()
    )
    assert pages.receivers() == boxes


def test_receive_js_asks_the_shell_for_the_page():
    assert 'sdcppShell.receive("img2img")' in pages.receive_js('img2img')


def test_shell_head_lists_the_pages_in_order():
    head = pages.shell_head([('txt2img', 'txt2img'), ('gallery', 'Gallery')])

    assert 'const PAGES = [["txt2img", "txt2img"], ["gallery", "Gallery"]];' in head
    assert head.startswith('<style>') and head.endswith('</script>')


def test_shell_head_cannot_be_closed_by_a_title():
    head = pages.shell_head([('evil', '</script><script>alert(1)')])

    assert head.count('</script>') == 1


def test_page_config_is_an_app_of_that_page_only():
    demo, boxes = _app()
    whole = demo.get_config_file()

    own = pages.page_config(whole, 'two')

    ids = [c['id'] for c in own['components']]
    assert boxes['two']._id in ids and boxes['one']._id not in ids
    assert len(own['dependencies']) == 1
    assert own['dependencies'][0]['targets'][0][0] == boxes['two']._id
    # Its only page is its main one
    assert own['current_page'] == ''
    assert list(own['page']) == ['']
    assert own['layout'] == whole['page']['two']['layout']
    assert [path for path, *_ in own['pages']] == ['']


def test_page_config_leaves_the_document_to_the_main_page():
    demo, _ = _app()
    whole = demo.get_config_file()
    whole.update(head='<script></script>', connect_heartbeat=True)

    own = pages.page_config(whole, 'one')

    assert not own['head']
    assert own['connect_heartbeat'] is False


def test_page_config_leaves_out_the_events_asked():
    with gr.Blocks() as demo:
        pass
    with demo.route('One', 'one'):
        box = gr.Textbox()
        box.change(lambda x: x, box, box, api_name='kept')
        demo.load(lambda: 'x', None, box, api_name='dropped')
    whole = demo.get_config_file()

    names = lambda own: sorted(d['api_name'] for d in own['dependencies'])

    assert names(pages.page_config(whole, 'one')) == ['dropped', 'kept']
    filtered = pages.page_config(whole, 'one', {'dropped'})
    assert names(filtered) == ['kept']
    assert filtered['page']['']['dependencies'] == [
        d['id'] for d in filtered['dependencies']
    ]


def test_page_config_is_a_copy():
    demo, _ = _app()
    whole = demo.get_config_file()

    own = pages.page_config(whole, 'one')
    own['components'][0]['props']['changed'] = True

    assert 'changed' not in pages.page_config(
        whole, 'one')['components'][0]['props']


def test_built_once_builds_the_config_when_it_ends(monkeypatch):
    create_app = App.__dict__['create_app']
    built = []
    real = gr.Blocks.get_config_file
    monkeypatch.setattr(
        gr.Blocks, 'get_config_file',
        lambda self: built.append(1) or real(self)
    )
    with gr.Blocks() as demo:
        pass
    built.clear()

    with pages.built_once(demo):
        for name in ('one', 'two', 'three'):
            with demo.route(name):
                gr.Textbox()
        assert not built

    assert len(built) == 1
    assert sorted(demo.config['page']) == ['', 'one', 'three', 'two']
    assert App.__dict__['create_app'] is create_app


def test_built_once_gives_gradio_back_when_a_page_fails():
    create_app = App.__dict__['create_app']
    with gr.Blocks() as demo:
        pass

    with pytest.raises(RuntimeError), pages.built_once(demo):
        raise RuntimeError("a page failed")

    assert App.__dict__['create_app'] is create_app
    assert 'get_config_file' not in vars(demo)


def test_serves_every_page_as_an_app_of_its_own():
    demo, boxes = _app()
    pages.serve(demo)
    client = TestClient(demo.app)

    served = client.get('/_page/one/config')

    assert served.status_code == 200
    ids = [c['id'] for c in served.json()['components']]
    assert boxes['one']._id in ids and boxes['two']._id not in ids
    assert served.json()['root'] == 'http://testserver'


@pytest.mark.parametrize('page', ['three', '%20'])
def test_does_not_serve_a_page_that_is_not_there(page):
    demo, _ = _app()
    pages.serve(demo)

    assert TestClient(demo.app).get(
        f'/_page/{page}/config').status_code == 404


def test_serves_nothing_to_who_has_not_logged_in():
    demo, _ = _app()
    demo.app.auth = {'ann': 'secret'}
    pages.serve(demo)

    assert TestClient(demo.app).get(
        '/_page/one/config').status_code == 401
