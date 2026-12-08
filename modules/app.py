"""sd.cpp-webui - application wiring and launch logic."""

import argparse
import json
import os
import re
import sys
import warnings

import gradio as gr

from modules.extensions.loader import load_extensions
from modules.extensions.ui import (
    extension_tabs,
    has_extensions,
    render_extension_tab,
    render_extension_tabs,
    render_extensions_info,
    render_extensions_info_content,
)
from modules.interfaces.common.gallery_tab import (
    SYNC_JS,
    cpy_2_any2video_btn,
    cpy_2_img2img_btn,
    cpy_2_imgedit_btn,
    cpy_2_txt2img_btn,
    cpy_2_upscale_btn,
    def_page,
    gallery,
    gallery_block,
    gallery_manager,
    info_params,
    page_num_select,
    path_info,
    txt2img_ctrl,
)
from modules.interfaces.common.models_tab import models_block
from modules.interfaces.common.settings_tab import (
    bind_saving,
    restart_btn,
    settings_block,
)
from modules.settings import ConfigManager
from modules.ui.constants import FIELDS, SAMPLERS, SCHEDULERS
from modules.utils import pages
from modules.utils.decrypted_image_server import register_decrypted_image_route
from modules.utils.sdcpp_utils import restart_server
from modules.utils.ui_events import GALLERY_CSS, RESYNC_JS


def _is_within(real_path: str, base_real_path: str) -> bool:
    """Return True iff `real_path` equals or is a descendant of `base_real_path`.

    Compares inode identity (st_dev, st_ino) of each ancestor rather than
    string prefixes, so it is correct on case-insensitive filesystems
    (macOS APFS, Windows NTFS), case-sensitive filesystems (Linux ext4,
    case-sensitive APFS), across Unicode NFD/NFC differences, through
    symlinks, across bind mounts and mount points, across Windows drive
    letters, with trailing separators, and with non-existent suffixes.

    `real_path` and `base_real_path` are expected to be absolute and
    already passed through os.path.realpath.
    """
    try:
        base_stat = os.stat(base_real_path)
    except OSError:
        # Base does not exist: nothing can be within it.
        return False

    current = real_path
    while True:
        try:
            if os.path.samestat(os.stat(current), base_stat):
                return True
        except OSError:
            # Component absent or unreadable; keep walking upward —
            # a shallower ancestor may still match.
            pass

        parent = os.path.dirname(current)
        if parent == current:          # reached the root / drive root
            return False
        current = parent


def build_page_js(scheme: str):
    """On-page-load JS: forces the color scheme, resyncs the
    generation outputs when the page becomes visible again and keeps
    the Gallery in sync with its folder.
    Gradio dark mode is a 'dark' class on <body> (light/dark CSS vars
    are both served), so no reload is needed."""
    scheme = str(scheme or 'system').lower()
    if scheme == 'dark':
        action = "document.body.classList.add('dark');"
    elif scheme == 'light':
        action = "document.body.classList.remove('dark');"
    else:
        action = ""
    resync = RESYNC_JS + SYNC_JS
    if pages.ENABLED:
        # Every page runs this, all in the same document: Gradio sets
        # the color scheme again for each, but one resync is enough
        resync = (
            "if (!window.sdcppResync) {\n"
            f"window.sdcppResync = true;{resync}}}\n"
        )
    return f"function refresh() {{\n    {action}\n{resync}}}"


warnings.filterwarnings("ignore", message=".*HTTP_422_UNPROCESSABLE_ENTITY.*")

os.environ['GRADIO_ANALYTICS_ENABLED'] = 'False'
config = ConfigManager()

theme = config.get('def_theme')


def create_copy_fn(tab_id: str, fields: list | None = None) -> callable:
    """
    Creates a function that switches to a specific tab
    and passes through its arguments.

    Args:
        tab_id (str): The ID of the selected tab.

    Returns:
        A function suitable for a Gradio .click() event.
    """
    def copy_fn(*args):
        # The first return value switches the tab,
        # the rest are the passed-through arguments.
        values = args
        if fields:
            values = []
            for name, value in zip(fields, args):
                if name == 'sampling' and value not in SAMPLERS:
                    value = config.get('def_sampling')
                elif name == 'scheduler' and value not in SCHEDULERS:
                    value = config.get('def_scheduler')
                values.append(value)
        return [gr.Tabs(selected=tab_id), *values]
    return copy_fn


def copy_to_imgedit(width, height, path_info):
    gallery_path = [path_info] if path_info else []
    return [gr.Tabs(selected="imgedit"), width, height, gallery_path]


def lazy_load_gallery(is_loaded, page, ctrl, request: gr.Request = None):
    if is_loaded:
        # If already loaded, return existing values (do nothing)
        return (
            gr.skip(), gr.skip(), True
        )

    results = gallery_manager.reload_gallery(page, ctrl, request=request)

    return *results, True


def get_allowed_paths(config_data, base_path: str) -> list:
    """Parses config to find allowed external or linked directories."""
    allowed_paths = []
    dirs = [
        val for key, val in config_data.items()
        if key.endswith('_dir') and key != 'ext_dir'
        and isinstance(val, str) and val
    ]

    base_real_path = os.path.realpath(base_path)

    for path in dirs:
        expanded_path = os.path.expanduser(path)
        abs_path = os.path.abspath(expanded_path)

        # STRIP TRAILING SLASHES: islink() is False for paths ending in a separator
        is_link = os.path.islink(abs_path.rstrip(os.sep))

        real_path = os.path.realpath(abs_path)
        is_external = not _is_within(real_path, base_real_path)

        if is_link or is_external:
            allowed_paths.append(abs_path)
            if real_path != abs_path:
                allowed_paths.append(real_path)

    unique_paths = list(set(allowed_paths))
    if unique_paths:
        print("Allowing external/linked directories:")
        for p in unique_paths:
            print(f" - {p}")
        print()
    return unique_paths


def load_credentials(filepath: str = "credentials.json"):
    """
    Loads usernames and passwords from a JSON file.
    Expected format: {"username1": "password1", "username2": "password2"}
    """
    try:
        if os.path.exists(filepath):
            with open(filepath) as file:
                data = json.load(file)

            # Gradio expects auth to be a list of tuples:
            # [("user", "pass"), ...]
            return list(data.items())
        else:
            print(f"Credentials file '{filepath}' not found.")
            return None
    except Exception as e:
        print(f"Error reading credentials: {e}")
        return None


def build_launch_args(
    listen: bool, share: bool, autostart: bool, credentials: bool
) -> dict:

    launch_args = {}

    if listen:
        launch_args["server_name"] = "0.0.0.0"
    if share:
        launch_args["share"] = True
    if autostart:
        launch_args["inbrowser"] = True

    if credentials:
        auth_data = load_credentials()
        if auth_data:
            print(f"Secure mode enabled with {len(auth_data)} users.")
            launch_args["auth"] = auth_data
        else:
            print("ERROR: Secure mode requested but no valid credentials were loaded.")
            print("Refusing to launch without authentication. Fix or create credentials.json and retry.")
            sys.exit(1)

    return launch_args


def load_tab_modules(server):
    """Import the active mode's tab modules and return them as a dict.

    Must be called before entering the main block's context: each tab
    module builds its own gr.Blocks at import, and a gr.Blocks built
    inside an active Blocks context gets merged into that context's
    tree, breaking the layout. Only the active mode's tabs are built.
    """
    if server:
        from modules.interfaces.server import (
            any2video_tab,
            img2img_tab,
            imgedit_tab,
            txt2img_tab,
            upscale_tab,
        )
        return dict(t2i=txt2img_tab, i2i=img2img_tab, ie=imgedit_tab,
                    v2v=any2video_tab, up=upscale_tab)
    from modules.interfaces.cli import (
        any2video_tab,
        convert_tab,
        img2img_tab,
        imgedit_tab,
        txt2img_tab,
        upscale_tab,
    )
    return dict(t2i=txt2img_tab, i2i=img2img_tab, ie=imgedit_tab,
                v2v=any2video_tab, up=upscale_tab, cvt=convert_tab)


def mode_tabs(server, m):
    """The (title, id, block) of the app's own tabs, in order."""
    t2i, i2i, ie, v2v, up = m['t2i'], m['i2i'], m['ie'], m['v2v'], m['up']
    if server:
        return [
            ("txt2img", "txt2img", t2i.txt2img_server_block),
            ("img2img", "img2img", i2i.img2img_server_block),
            ("imgedit", "imgedit", ie.imgedit_server_block),
            ("any2video", "any2video", v2v.any2video_server_block),
            ("Gallery", "gallery", gallery_block),
            ("Upscaler", "upscale", up.upscale_server_block),
            ("Models", "models", models_block),
            ("Settings", "settings", settings_block),
        ]
    return [
        ("txt2img", "txt2img", t2i.txt2img_block),
        ("img2img", "img2img", i2i.img2img_block),
        ("imgedit", "imgedit", ie.imgedit_block),
        ("any2video", "any2video", v2v.any2video_block),
        ("Gallery", "gallery", gallery_block),
        ("Upscaler", "upscale", up.upscale_block),
        ("Checkpoint Converter", "convert", m['cvt'].convert_block),
        ("Models", "models", models_block),
        ("Settings", "settings", settings_block),
    ]


def copy_targets(server, m):
    """The components the Gallery's "Copy to" buttons fill."""
    t2i, i2i, ie, v2v, up = m['t2i'], m['i2i'], m['ie'], m['v2v'], m['up']
    if server:
        return {
            't2i': t2i.txt2img_server_params,
            'i2i': i2i.img2img_server_params,
            'i2i_inp': i2i.img_inp_img2img_server,
            'ie_width': ie.width_imgedit_server,
            'ie_height': ie.height_imgedit_server,
            'ie_ref': ie.ref_img_imgedit_server,
            'v2v': v2v.any2video_server_params,
            'v2v_inp': v2v.img_inp_any2video_server,
            'up': up.img_inp_upscale_server,
        }
    return {
        't2i': t2i.txt2img_params,
        'i2i': i2i.img2img_params,
        'i2i_inp': i2i.img_inp_img2img,
        'ie_width': ie.width_imgedit,
        'ie_height': ie.height_imgedit,
        'ie_ref': ie.ref_img_imgedit,
        'v2v': v2v.any2video_params,
        'v2v_inp': v2v.img_inp_any2video,
        'up': up.img_inp_upscale,
    }


def render_tabs_ui(server, m):
    """Render the whole app as the tabs of one page."""
    mode = "server" if server else "cli"
    gr.Markdown(f"# <center>sd.cpp-webui - {mode}</center>")
    with gr.Tabs() as tabs:
        for title, tab_id, block in mode_tabs(server, m):
            if tab_id == "settings":
                render_extension_tabs()
            with gr.TabItem(title, id=tab_id) as tab:
                block.render()
            if tab_id == "gallery":
                gallery_tab = tab
        render_extensions_info()

    return tabs, gallery_tab, copy_targets(server, m)


def copy_bindings(ui):
    """
    The Gallery's "Copy to" buttons, as
    (button, tab id, function, inputs, components it fills).
    """
    common_inputs = [info_params[f] for f in FIELDS]
    t2i_params, i2i_params, v2v_params = ui['t2i'], ui['i2i'], ui['v2v']
    return [
        (
            cpy_2_txt2img_btn, "txt2img",
            create_copy_fn("txt2img", FIELDS),
            common_inputs,
            [t2i_params[f] for f in FIELDS],
        ),
        (
            cpy_2_img2img_btn, "img2img",
            create_copy_fn("img2img", FIELDS + ['input_image']),
            common_inputs + [path_info],
            [i2i_params[f] for f in FIELDS] + [ui['i2i_inp']],
        ),
        (
            cpy_2_imgedit_btn, "imgedit",
            copy_to_imgedit,
            [info_params['width'], info_params['height'], path_info],
            [ui['ie_width'], ui['ie_height'], ui['ie_ref']],
        ),
        (
            cpy_2_any2video_btn, "any2video",
            create_copy_fn("any2video", FIELDS + ['input_image']),
            common_inputs + [path_info],
            [v2v_params[f] for f in FIELDS] + [ui['v2v_inp']],
        ),
        (
            cpy_2_upscale_btn, "upscale",
            create_copy_fn("upscale"),
            [path_info],
            [ui['up']],
        ),
    ]


def bind_ui_events(tabs, gallery_tab, gallery_loaded_state, ui):
    gallery_tab.select(
        fn=lazy_load_gallery,
        inputs=[gallery_loaded_state, def_page, txt2img_ctrl],
        outputs=[
            gallery, page_num_select, gallery_loaded_state
        ]
    )

    # Copy data from a gallery image to a tab, and switch to it.
    for button, _tab_id, copy_fn, inputs, targets in copy_bindings(ui):
        button.click(copy_fn, inputs=inputs, outputs=[tabs, *targets])

    restart_btn.click(
        fn=restart_server,
        inputs=[],
        outputs=[]
    )

    # The defaults that changed, to the settings of every tab
    for saved in bind_saving():
        saved.then(
            pages.taken_all, inputs=None, outputs=pages.receivers(),
            show_progress="hidden"
        )


def bind_page_copies(ui):
    """
    The "Copy to" buttons when every tab is a page: the values are
    handed over to the page, which the shell then opens and which
    takes them.
    """
    def hand_over(tab_id, copy_fn, targets):
        def run(request: gr.Request, *args):
            # The first value would switch the tab; an image that is
            # not selected is no image, not an empty path
            values = [
                None if isinstance(target, gr.Image) and not value
                else value
                for target, value in zip(targets, copy_fn(*args)[1:])
            ]
            pages.hand_over(tab_id, targets, values, request)
        return run

    for button, tab_id, copy_fn, inputs, targets in copy_bindings(ui):
        button.click(
            hand_over(tab_id, copy_fn, targets), inputs=inputs, outputs=None
        ).then(
            fn=None, inputs=None, outputs=None,
            js=pages.receive_js(tab_id)
        )


def build_tabs(server, m):
    """Build the app as one page, with every tab in it."""
    with gr.Blocks(title="sd.cpp-webui") as sdcpp:
        gallery_loaded_state = gr.State(value=False)
        tabs, gallery_tab, ui = render_tabs_ui(server, m)
        bind_ui_events(tabs, gallery_tab, gallery_loaded_state, ui)
    return sdcpp


def _extension_page_path(title: str, index: int) -> str:
    """A safe route path for an extension tab, never colliding with built-ins."""
    slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')
    return f"ext-{slug or index}"


def build_pages(server, m):
    """
    Build the app with every tab as a page of its own (--pages). The
    main page stays empty: it becomes the shell that shows the others
    (see pages.shell_head).
    """
    ui = copy_targets(server, m)

    with gr.Blocks(title="sd.cpp-webui") as sdcpp:
        pass

    with pages.built_once(sdcpp):
        for title, tab_id, block in mode_tabs(server, m):
            if tab_id == "settings":
                for index, (ext_title, render) in enumerate(
                    extension_tabs(), start=1
                ):
                    with sdcpp.route(
                        ext_title, _extension_page_path(ext_title, index)
                    ):
                        render_extension_tab(ext_title, render)
            with sdcpp.route(title, tab_id):
                block.render()
                if tab_id == "gallery":
                    sdcpp.load(
                        fn=gallery_manager.reload_gallery,
                        inputs=[def_page, txt2img_ctrl],
                        outputs=[gallery, page_num_select]
                    )
                    bind_page_copies(ui)
                elif tab_id == "settings":
                    restart_btn.click(
                        fn=restart_server, inputs=[], outputs=[])
                    # The defaults that changed, to every page
                    for saved in bind_saving():
                        saved.then(
                            fn=None, inputs=None, outputs=None,
                            js=pages.take_js()
                        )

        if has_extensions():
            with sdcpp.route("Extensions", "extensions"):
                render_extensions_info_content()

    return sdcpp


def shell_pages(sdcpp):
    """The (path, title) of the pages the shell shows, in order."""
    return [(path, title) for path, title, _shown in sdcpp.pages if path]


def sdcpp_launch(
    server: bool = False, listen: bool = False,
    share: bool = False, autostart: bool = False,
    credentials: bool = False, insecure_dir: bool = False
):
    """Logic for launching sdcpp based on arguments"""
    launch_args = build_launch_args(listen, share, autostart, credentials)

    if insecure_dir:
        launch_args["allowed_paths"] = get_allowed_paths(
            config.data, os.path.abspath(os.getcwd())
        )

    # Must happen before entering the main block's context; see
    # load_tab_modules for why.
    tab_modules = load_tab_modules(server)

    build = build_pages if pages.ENABLED else build_tabs
    sdcpp = build(server, tab_modules)

    page_js = build_page_js(config.get('def_color_scheme'))
    if pages.ENABLED:
        launch_args["head"] = pages.shell_head(shell_pages(sdcpp))
        # The pages are served once the app is there
        launch_args["prevent_thread_lock"] = True

    # Serves the encrypted images decrypted, in memory, on the app the
    # launch call below was given (see _app)
    register_decrypted_image_route(sdcpp)

    # Pass the arguments to sdcpp.launch with argument unpacking
    sdcpp.launch(
        css="footer {visibility: hidden}" + GALLERY_CSS + (
            pages.PAGES_CSS if pages.ENABLED else ""
        ),
        theme=theme or "default", js=page_js,
        _app=sdcpp.app,
        **launch_args
    )
    if pages.ENABLED:
        pages.serve(sdcpp)
        sdcpp.block_thread()


def main():
    """Main"""
    if os.environ.get('SDCPP_IS_RESTART') == 'true':
        print("\n" + "="*60)
        print(" SERVER RESTARTED SUCCESSFULLY")
        print(" Please refresh your web browser to apply the changes.")
        print("="*60 + "\n")

        del os.environ['SDCPP_IS_RESTART']

    parser = argparse.ArgumentParser(
        prog='main.py',
        description='Process optional arguments', allow_abbrev=False
    )
    parser.add_argument(
        '--server',
        action='store_true',
        help='Run stable-diffusion.cpp\'s server mode'
    )
    parser.add_argument(
        '--listen',
        action='store_true',
        help='Listen on 0.0.0.0'
    )
    parser.add_argument(
        '--share',
        action='store_true',
        help="Share sd.cpp-webui online with a link"
    )
    parser.add_argument(
        '--autostart',
        action='store_true',
        help='Automatically launch in a new browser tab'
    )
    parser.add_argument(
        '--credentials',
        action='store_true',
        help='Enable password protection using credentials.json'
    )
    parser.add_argument(
        '--allow-insecure-dir',
        action='store_true',
        help='Allows the usage of external or linked directories based on config.json'
    )
    parser.add_argument(
        '--extensions',
        action='store_true',
        help='Enable extensions: install their requirements and load '
             'them from the extensions folder'
    )
    parser.add_argument(
        '--pages',
        action='store_true',
        help='Open every tab as a page of its own (faster page loads, '
             'experimental)'
    )
    args = parser.parse_args()

    load_extensions(config)

    sdcpp_launch(
        args.server, args.listen, args.share, args.autostart,
        args.credentials, args.allow_insecure_dir
    )
