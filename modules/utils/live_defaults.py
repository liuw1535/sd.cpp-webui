"""sd.cpp-webui - saved defaults apply without a restart

A setting of a tab starts at its default, which is read when the tab is
built: the tabs keep the defaults of when the WebUI started. So the
defaults that changed since then are given to the settings that started
at them, the same way in both cases, so that a tab ends up the same:
handed over to the tabs that are open when defaults are saved, which
take them at once (see pages.hand_over), and given to a tab every time
it loads.
"""

import copy
from contextlib import contextmanager

import gradio as gr
from gradio.context import Context

from modules.options import registry
from modules.shared_instance import config
from modules.utils import pages

# 'in_<name>' -> 'def_<name>'
_DEFAULT_KEYS = registry.default_key_map()

# tab -> {'def_<name>': the component that started at it}
_followers = {}
# 'def_<name>' -> the default the tabs were built with
_built_with = {}


def follow(tab: str, keys, components):
    """
    Makes the settings of a tab follow their defaults, given as their
    'in_<name>' keys and components. The tab must receive them (see
    pages.receive). Must be called once for a tab, inside its Blocks.
    """
    of_tab = _followers.setdefault(tab, {})
    for key, component in zip(keys, components):
        default_key = _DEFAULT_KEYS.get(key)
        # Only a setting that does start at its default as it is saved
        if (default_key in config.data
                and component.value == config.get(default_key)):
            of_tab[default_key] = component
            _built_with[default_key] = copy.deepcopy(component.value)

    if not of_tab:
        return
    api_name = f"changed_defaults_{tab}"
    Context.root_block.load(
        fn=lambda: changed_since_built(tab), inputs=None,
        outputs=list(of_tab.values()), show_progress="hidden",
        api_name=api_name, api_visibility="undocumented"
    )
    # Nothing to give a page as long as no default has changed
    pages.optional_event(api_name, lambda: any(
        config.get(key) != _built_with[key] for key in of_tab
    ))


def changed_since_built(tab: str):
    """
    The defaults that are not the ones a tab was built with, for the
    settings that follow them; the others are left alone.
    """
    values = [
        gr.skip() if config.get(key) == _built_with[key] else config.get(key)
        for key in _followers[tab]
    ]
    # A single output takes its value as it is, not a list of one
    return values[0] if len(values) == 1 else values


@contextmanager
def applied(request=None):
    """
    The defaults that change inside this context reach the settings
    that follow them, in the tabs that who changed them has open.
    """
    before = {key: copy.deepcopy(config.get(key)) for key in _built_with}
    yield
    changed = {
        key: config.get(key) for key in _built_with
        if config.get(key) != before[key]
    }
    for tab, of_tab in _followers.items():
        components = [of_tab[key] for key in of_tab if key in changed]
        values = [changed[key] for key in of_tab if key in changed]
        if components:
            pages.hand_over(tab, components, values, request)
