"""The whole app builds as tabs, or with every tab as a page (--pages)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# The tab modules read the flag when they are imported, so each layout is
# built in a process of its own
BUILD = """
import json, sys
import gradio as gr
from modules import app
built = {}
gr.Blocks.launch = lambda self, *args, **kwargs: built.setdefault('app', self)
gr.Blocks.block_thread = lambda self: None
app.sdcpp_launch(server='--server' in sys.argv)
config = built['app'].get_config_file()
print(json.dumps(
    {path: len(page['components']) for path, page in config['page'].items()}
))
"""

# The main page ('') is the shell of the others
COMMON = ['', 'txt2img', 'img2img', 'imgedit', 'any2video', 'gallery',
          'upscale', 'models', 'settings']

pytestmark = pytest.mark.skipif(
    os.name == 'nt', reason="needs the stub sd executables"
)


def _build(*flags) -> dict:
    done = subprocess.run(
        [sys.executable, '-c', BUILD, *flags],
        capture_output=True, text=True, check=True,
        cwd=Path(__file__).resolve().parent.parent,
    )
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize('flags, paths', [
    ((), [*COMMON, 'convert']),
    (('--server',), COMMON),
])
def test_every_tab_is_a_page(flags, paths):
    sizes = _build('--pages', *flags)

    assert sorted(sizes) == sorted(paths)
    # The shell has nothing of its own to build
    assert sizes[''] == 0
    # The point of the pages: none carries the whole app
    whole = sum(sizes.values())
    assert max(sizes.values()) < whole / 3


def test_without_the_flag_the_app_is_one_page():
    assert list(_build()) == ['']


@pytest.mark.parametrize('title, index, expected', [
    ('My Ext', 1, 'ext-my-ext'),
    ('日本語', 1, 'ext-1'),
    ('✨', 2, 'ext-2'),
    ('Settings', 1, 'ext-settings'),
    ('Extensions', 1, 'ext-extensions'),
])
def test_extension_page_path_is_safe_and_distinct(title, index, expected):
    import gradio as gr

    from modules.app import _extension_page_path

    path = _extension_page_path(title, index)
    assert path == expected
    with gr.Blocks() as demo:
        pass
    with demo.route(title, path):
        gr.Textbox()
    with demo.route('Settings', 'settings'):
        gr.Textbox()
    with demo.route('Extensions', 'extensions'):
        gr.Textbox()
    assert [p for p, *_ in demo.pages] == ['', path, 'settings', 'extensions']
