"""sd.cpp-webui - one page per tab (--pages)

With --pages every tab is a page of its own, so the browser only builds
the page it shows instead of the whole app. The main page is a small
shell: the navbar and, under it, every page as a Gradio app of its own
in the same document (#img2img is the one on screen). The page that is
open is built first and the others after it, in the background, so
switching to them is immediate. A page that is left stays as it is.

The pages are separate apps, so one cannot fill the components of
another: the Gallery's "Copy to" buttons hand the values over to the
page (hand_over), which takes them when the shell opens it (receive).

It relies on how Gradio works inside, which is not documented and can
change with its version: see docs/pages.md.
"""

import gzip
import json
import sys
import threading
from contextlib import contextmanager
from functools import lru_cache

import gradio as gr
from fastapi import Depends, HTTPException, Request, Response
from gradio import route_utils, utils
from gradio.routes import App, ORJSONResponse

ENABLED = '--pages' in sys.argv

# page -> the components it can be handed values for, in order
_components = {}
# (user, page) -> {position of the component: value}
_handed = {}
_lock = threading.Lock()

# The navbar is the one of the shell, not Gradio's own.
# The selector outweighs Gradio's scoped one.
PAGES_CSS = """
.nav-holder.nav-holder {
    display: none;
}
"""

_SHELL_CSS = """
#sdcpp-shell {
    display: flex;
    flex-direction: column;
    flex-grow: 1;
    background: var(--body-background-fill);
    font-family: var(--font);
}
#sdcpp-shell nav {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: var(--size-2);
    padding: var(--size-2) var(--size-8);
    border-bottom: solid 1px var(--border-color-primary);
}
#sdcpp-shell nav a {
    padding: var(--size-1) var(--size-2);
    border: var(--block-border-width) solid transparent;
    border-radius: var(--block-radius);
    color: var(--body-text-color-subdued);
    text-decoration: none;
}
#sdcpp-shell nav a.active {
    color: var(--body-text-color);
    border-color: var(--block-border-color);
    background-color: var(--block-background-fill);
}
#sdcpp-pages {
    position: relative;
    display: flex;
    flex-direction: column;
    flex-grow: 1;
}
/* A page is built laid out, as its components measure themselves,
   but out of sight and out of the way of the page on screen */
#sdcpp-pages > gradio-app {
    display: flex;
    flex-direction: column;
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 0;
    overflow: hidden;
    visibility: hidden;
}
#sdcpp-pages > gradio-app.built {
    display: none;
}
#sdcpp-pages > gradio-app.active {
    display: flex;
    position: static;
    height: auto;
    overflow: visible;
    visibility: visible;
    flex-grow: 1;
}
"""

# Runs when the main page loads: Gradio adds the <head> of the app once
# it has the config of the page. A page opened on its own goes to the
# shell; the main page becomes the shell.
_SHELL_JS = """
(() => {
    const PAGES = __PAGES__;
    const paths = PAGES.map(([path]) => path);
    const here = location.pathname.split('/').filter(Boolean).pop() || '';
    if (paths.includes(here)) {
        const up = location.pathname.endsWith('/') ? '../#' : './#';
        location.replace(up + here);
        return;
    }
    if (window.sdcppShell) return;

    // Gradio gives this config, the one of the main page, to every app
    // of the document instead of loading theirs. The main app has it
    // by now. null and not undefined: being defined is also how Gradio
    // tells that the document comes from the app.
    window.gradio_config = null;

    const root = document.createElement('div');
    root.id = 'sdcpp-shell';
    const nav = document.createElement('nav');
    const holder = document.createElement('div');
    holder.id = 'sdcpp-pages';
    root.append(nav, holder);
    // The main page has nothing to show
    const main = document.querySelector('gradio-app');
    main.style.display = 'none';
    main.before(root);

    // page -> {app: its element, built: resolved once it is built}
    const apps = {};
    const shell = window.sdcppShell = { page: null };
    const links = {};

    const build = (page) => {
        if (apps[page]) return apps[page];
        // Gradio reads the attributes when the element is created,
        // which in a template is not before it is in the document
        const template = document.createElement('template');
        template.innerHTML = '<gradio-app></gradio-app>';
        const app = template.content.firstChild;
        app.setAttribute(
            'src', new URL('_page/' + page, document.baseURI).href
        );
        app.setAttribute('embed', 'false');
        app.setAttribute('eager', 'true');
        app.setAttribute('control_page_title', 'false');
        // Built: its content is there and its loading status is gone
        const built = new Promise((resolve) => {
            const watch = new MutationObserver(() => {
                if (!app.querySelector('main')
                        || app.querySelector('.main > .wrap.default')) return;
                watch.disconnect();
                resolve();
            });
            watch.observe(app, { childList: true, subtree: true });
        }).then(() => app.classList.add('built'));
        holder.append(app);
        return apps[page] = { app, built };
    };
    const show = (page) => {
        if (!paths.includes(page)) page = paths[0];
        if (page === shell.page) return;
        build(page);
        for (const [path, { app }] of Object.entries(apps)) {
            app.classList.toggle('active', path === page);
        }
        for (const [path, link] of Object.entries(links)) {
            link.classList.toggle('active', path === page);
        }
        shell.page = page;
    };
    const open = (page) => {
        show(page);
        if (location.hash.slice(1) !== page) location.hash = page;
    };

    // Makes a page take what it was handed over
    // (see hand_over and receive)
    const take = (page) => {
        const { app, built } = build(page);
        built.then(() => app.querySelectorAll('.page-receive').forEach(
            (el) => (el.matches('button') ? el : el.querySelector('button'))
                ?.click()
        ));
    };
    shell.receive = (page) => {
        open(page);
        take(page);
    };
    shell.takeAll = () => paths.forEach(take);

    for (const [path, title] of PAGES) {
        const link = links[path] = document.createElement('a');
        link.href = '#' + path;
        link.textContent = title;
        // Not left to hashchange, which comes later
        link.addEventListener('click', (event) => {
            if (event.button || event.ctrlKey || event.metaKey
                    || event.shiftKey) return;
            event.preventDefault();
            open(path);
        });
        nav.append(link);
    }
    window.addEventListener(
        'hashchange', () => show(location.hash.slice(1))
    );
    show(location.hash.slice(1));

    // The other pages, one at a time and while the browser is idle.
    // A page that fails to build does not hold the others back.
    const idle = window.requestIdleCallback
        ? (run) => window.requestIdleCallback(run, { timeout: 2000 })
        : (run) => setTimeout(run, 200);
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    (async () => {
        await apps[shell.page].built;
        for (const page of paths) {
            await new Promise(idle);
            await Promise.race([build(page).built, wait(10000)]);
        }
    })();
})();
"""

# api name of an optional event -> whether it is needed now
_optional = {}

# What the config of the whole app says about all the pages
_ALL_PAGES_KEYS = {'components', 'dependencies', 'layout', 'page', 'pages'}


def shell_head(app_pages) -> str:
    """
    What goes in the <head> of the app to make the main page the shell
    of the others, given as (path, title).
    """
    # Inside a <script>, so nothing in a title may close it
    listed = json.dumps([list(p) for p in app_pages]).replace(
        '<', '\\x3c')
    return (
        f"<style>{_SHELL_CSS}</style>"
        f"<script>{_SHELL_JS.replace('__PAGES__', listed)}</script>"
    )


def optional_event(api_name: str, needed):
    """
    Makes an event, known by its api name, one that pages are only
    served while needed() says so: an event that runs when a page loads
    costs time even when it has nothing to do.
    """
    _optional[api_name] = needed


def unneeded_events() -> frozenset:
    """The api names of the optional events that are not needed now."""
    return frozenset(
        name for name, needed in _optional.items() if not needed()
    )


def page_config(config: dict, page: str, without=frozenset()) -> dict:
    """
    The config of an app that is only this page of the app with the
    given config: its main and only page, as the shell has the navbar.
    The events with the given api names are left out.
    """
    of_page = config['page'][page]
    components = set(of_page['components'])
    dependencies = set(of_page['dependencies'])
    own = {
        key: value for key, value in config.items()
        if key not in _ALL_PAGES_KEYS
    }
    own_dependencies = [
        d for d in config['dependencies']
        if d['id'] in dependencies and d.get('api_name') not in without
    ]
    own.update(
        components=[
            c for c in config['components'] if c['id'] in components
        ],
        dependencies=own_dependencies,
        layout=of_page['layout'],
        page={'': {
            **of_page,
            'dependencies': [d['id'] for d in own_dependencies],
        }},
        pages=[['', page, True]],
        current_page='',
        # The document has it from the main page
        head='',
        # A connection each, held open, and a browser allows 6 to an
        # address: the pages would leave none for their events
        connect_heartbeat=False,
    )
    return utils.safe_deepcopy(own)


def serve(blocks):
    """
    Serves every page as an app of its own, at _page/<page>, which is
    where the shell loads them from. Must be called once the Blocks is
    launched.
    """
    app = blocks.app
    # How Gradio's own config route tells who is asking
    get_current_user = next(
        dependency.call
        for route in app.routes if getattr(route, 'path', None) == '/config'
        for dependency in route.dependant.dependencies
        if dependency.call.__name__ == 'get_current_user'
    )

    # The config does not change once launched, and every page asks
    # for its own twice. Compressed, as it is most of what a page loads.
    @lru_cache(maxsize=64)
    def served(page, root, user, without):
        own = page_config(blocks.config, page, without)
        own['username'] = user
        return gzip.compress(ORJSONResponse(
            content=route_utils.update_root_in_config(own, root)
        ).body, compresslevel=6)

    @app.get('/_page/{page}/config')
    def config_of_page(
        page: str, request: Request, user: str = Depends(get_current_user)
    ):
        # As Gradio: nothing is served to who has not logged in
        protected = app.auth is not None or app.auth_dependency is not None
        if protected and user is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        if not page or page not in blocks.config['page']:
            raise HTTPException(status_code=404)
        root = route_utils.get_root_url(
            request=request,
            route_path=f"/_page/{page}/config",
            root_path=app.root_path
            or request.scope.get('root_path')
            or blocks.custom_mount_path,
        )
        body = served(page, root, user, unneeded_events())
        headers = {'Vary': 'Accept-Encoding'}
        if 'gzip' in request.headers.get('accept-encoding', ''):
            headers['Content-Encoding'] = 'gzip'
        else:
            body = gzip.decompress(body)
        return Response(
            content=body, media_type="application/json", headers=headers
        )


@contextmanager
def built_once(blocks):
    """
    Adding a page to a Blocks makes Gradio build the config and the app
    of the whole Blocks again, which with every tab as a page is most
    of the time the WebUI takes to start. Inside this context it does
    not, and the config is built when it ends; the app is built by
    launch() in any case.
    """
    create_app = App.__dict__['create_app']
    blocks.get_config_file = dict
    App.create_app = staticmethod(lambda *args, **kwargs: blocks.app)
    try:
        yield
    finally:
        del blocks.get_config_file
        App.create_app = create_app
    blocks.config = blocks.get_config_file()


def receive_js(page: str) -> str:
    """JS that opens a page and makes it take what it was handed."""
    return f"() => {{ window.sdcppShell.receive({json.dumps(page)}); }}"


def take_js() -> str:
    """JS that makes every page take what it was handed."""
    return "() => { window.sdcppShell.takeAll(); }"


def _user(request) -> str:
    return getattr(request, 'username', None) or ''


def hand_over(page: str, components, values, request=None):
    """Keeps values for some components of a page until it takes them."""
    known = _components[page]
    positions = []
    for one in components:
        found = [i for i, known_one in enumerate(known) if known_one is one]
        if not found:
            raise ValueError(f"The page {page!r} does not receive {one}")
        positions.append(found[0])
    with _lock:
        _handed.setdefault((_user(request), page), {}).update(
            zip(positions, values))


def taken(page: str, request=None):
    """
    What a page was handed over, which it only takes once. The
    components it was handed nothing for are left alone.
    """
    with _lock:
        handed = _handed.pop((_user(request), page), {})
    values = [
        handed.get(i, gr.skip()) for i in range(len(_components[page]))
    ]
    # A single output takes its value as it is, not a list of one
    return values[0] if len(values) == 1 else values


def receivers() -> list:
    """Every component that can be handed a value, page after page."""
    return [one for of_page in _components.values() for one in of_page]


def taken_all(request: gr.Request = None) -> list:
    """What every page was handed over, in the order of receivers()."""
    values = []
    for page, of_page in _components.items():
        handed = taken(page, request)
        values.extend(handed if len(of_page) != 1 else [handed])
    return values


def receive(page: str, components):
    """
    Makes a page able to be handed values for these components.
    Must be called inside the Blocks of the page.
    """
    if page in _components:
        raise ValueError(f"The page {page!r} already receives")
    components = list(components)
    _components[page] = components

    # With the whole app as one page, the app takes for all its tabs
    # (see taken_all)
    if not ENABLED:
        return

    def take(request: gr.Request):
        return taken(page, request)

    # Clicked by the shell (see _SHELL_JS)
    gr.Button(
        value="Receive", visible="hidden", elem_classes=["page-receive"]
    ).click(
        fn=take, inputs=None, outputs=components, show_progress="hidden"
    )
