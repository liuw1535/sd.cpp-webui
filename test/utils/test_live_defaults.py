"""Saved defaults reach the settings that started at them."""

from types import SimpleNamespace

import gradio as gr
import pytest

from modules.utils import live_defaults, pages


class FakeConfig:
    def __init__(self, data):
        self.data = data

    def get(self, key):
        return self.data.get(key)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(pages, '_components', {})
    monkeypatch.setattr(pages, '_handed', {})
    monkeypatch.setattr(live_defaults, '_followers', {})
    monkeypatch.setattr(live_defaults, '_built_with', {})
    monkeypatch.setattr(pages, '_optional', {})
    monkeypatch.setattr(live_defaults, '_DEFAULT_KEYS', {
        'in_steps': 'def_steps', 'in_cfg': 'def_cfg',
        'in_width': 'def_width', 'in_img': 'def_img',
    })
    monkeypatch.setattr(live_defaults, 'config', FakeConfig(
        {'def_steps': 20, 'def_cfg': 7.0, 'def_width': 512}
    ))


def _tab(name='txt2img'):
    """A tab of four settings: the third does not start at its default."""
    with gr.Blocks() as demo:
        boxes = [
            gr.Number(value=20), gr.Number(value=7.0),
            gr.Number(value=1024), gr.Textbox(value=None),
        ]
        pages.receive(name, boxes)
        live_defaults.follow(
            name, ['in_steps', 'in_cfg', 'in_width', 'in_img'], boxes
        )
    return demo, boxes


def test_only_the_defaults_that_changed_are_handed_over():
    _, boxes = _tab()

    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 33

    assert pages.taken('txt2img') == [33, gr.skip(), gr.skip(), gr.skip()]
    # The tab itself stays as it was built
    assert boxes[0].value == 20


def test_nothing_changed_hands_nothing_over():
    _tab()

    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 20

    assert pages.taken('txt2img') == [gr.skip()] * 4


def test_a_setting_that_did_not_start_at_its_default_is_left_alone():
    _, boxes = _tab()

    with live_defaults.applied():
        live_defaults.config.data['def_width'] = 768

    assert pages.taken('txt2img') == [gr.skip()] * 4
    assert boxes[2].value == 1024


def test_a_setting_without_a_saved_default_is_not_followed():
    # None is also what the config gives for a default it does not have
    _tab()

    assert 'def_img' not in live_defaults._followers['txt2img']


def test_every_tab_gets_the_default_for_who_saved_it():
    _tab('txt2img')
    _tab('img2img')
    ann = SimpleNamespace(username='ann')

    with live_defaults.applied(ann):
        live_defaults.config.data['def_cfg'] = 4.5

    assert pages.taken('img2img') == [gr.skip()] * 4
    assert pages.taken('txt2img', ann)[1] == 4.5
    assert pages.taken('img2img', ann)[1] == 4.5


def test_a_tab_that_loads_gets_what_changed_since_it_was_built():
    _tab()
    assert live_defaults.changed_since_built('txt2img') == [gr.skip()] * 2

    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 33
    with live_defaults.applied():
        live_defaults.config.data['def_cfg'] = 4.5

    assert live_defaults.changed_since_built('txt2img') == [33, 4.5]


def test_pages_only_get_the_load_event_while_a_default_differs():
    _tab()
    assert pages.unneeded_events() == {'changed_defaults_txt2img'}

    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 33
    assert pages.unneeded_events() == frozenset()

    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 20
    assert pages.unneeded_events() == {'changed_defaults_txt2img'}


def test_a_default_saved_back_is_no_longer_given_on_load():
    _tab()
    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 33
    pages.taken('txt2img')

    with live_defaults.applied():
        live_defaults.config.data['def_steps'] = 20

    # The tabs that are open go back to it, a tab that loads has it
    assert pages.taken('txt2img')[0] == 20
    assert live_defaults.changed_since_built('txt2img') == [gr.skip()] * 2


def test_a_tab_gives_what_changed_when_it_loads():
    demo, boxes = _tab()

    loads = [
        fn for fn in demo.fns.values()
        if any(event == 'load' for _, event in fn.targets)
    ]
    assert [[c._id for c in fn.outputs] for fn in loads] == [
        [boxes[0]._id, boxes[1]._id]
    ]


def test_taken_all_follows_the_order_of_the_receivers():
    _, first = _tab('txt2img')
    with gr.Blocks():
        single = gr.Textbox()
        pages.receive('upscale', [single])
    pages.hand_over('upscale', [single], ['image.png'])
    pages.hand_over('txt2img', [first[1]], [3.0])

    assert pages.receivers() == [*first, single]
    assert pages.taken_all() == [
        gr.skip(), 3.0, gr.skip(), gr.skip(), 'image.png'
    ]
