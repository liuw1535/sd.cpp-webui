# One page per tab (`--pages`)

By default the WebUI is a single page with every tab in it. The browser builds
the whole page before it shows anything, which is most of the time the WebUI
takes to open.

With `--pages` every tab is a page of its own:

```
./sdcpp_webui.sh --pages
.\sdcpp_webui_windows.ps1 -Pages
```

It is **experimental**: it relies on how Gradio works inside, which is not
documented and can change with any Gradio version (see
[What it relies on](#what-it-relies-on)). The default layout does not.

## What changes for the user

- **Opening the WebUI.** The page you open is shown as soon as it is built. The
  others are built behind it, one at a time, while the browser is idle.
- **Switching.** The tabs at the top switch without reloading the window. The
  address shows the page (`http://localhost:7860/#img2img`), so a page can be
  bookmarked and the browser's back button works. An address of the old kind
  (`/img2img`) goes to the same page.
- **Leaving a page.** A page that is left stays as it is, as a tab does: its
  settings, its outputs and a generation that is running.
- **Reloading the window.** Every page starts again from the defaults, as with
  tabs.
- **Gallery.** The "Copy to" buttons open the page they copy to.
- **Extensions.** A tab an extension adds is a page too, and the Extensions tab
  is the last page.

What does not change: the settings, the saved defaults (they reach every page
when they are saved, see below), `--server`, `--credentials` (the pages are
only served after the login), the color scheme.

## What to expect

Measured on one machine with Chrome, CLI mode, against the default layout:

| | Tabs (default) | `--pages` |
| --- | --- | --- |
| WebUI start, to listening | 1.70 s | 1.68 s |
| First page ready | 2.27 s | 0.25 s |
| First page ready, CPU 4 times slower | 8.69 s | 0.90 s |
| Browser blocked while loading | 1.95 s | 0.30 s |
| Loaded over the network | 3.86 MB | 0.38 MB |
| Switching tab | 2 frames, Gallery 139 ms the first time | 2 frames |
| Browser memory (JS heap) once loaded | 64 MB | 80 MB |
| Browser memory once every tab was opened | 80 MB | 80 MB |

The memory is the price: every page is ready, so the browser holds from the
start what the default layout holds once every tab was opened.

Known limits:

- A page with a generation running keeps a connection open, and a browser
  allows about six to one address: generating in more than about five pages at
  once stalls the rest until one ends.
- The server is not told when a window closes (see the heartbeat below). What
  it keeps for a window is dropped by Gradio's own limit instead.
- Not tried in a browser: Firefox, share links, extension pages, `--server`.

## How it works

The code is in `modules/utils/pages.py`; `build_pages` in `modules/app.py`
builds the app.

```
 main page ("/")      empty: it only carries the shell, in its <head>
   │
   ▼
 shell                the navbar, and one <gradio-app> for every page,
   │                  all in the same document
   ▼
 page                 a Gradio app of its own, loaded from
                      /_page/<page>/config
```

- **Pages.** Every tab is a Gradio page (`Blocks.route`). The main page has no
  components.
- **Shell.** The `<head>` of the app turns the main page into the shell: it
  hides the main app and adds the navbar and the pages. The page in the address
  is built first and shown; the others are built hidden and stay hidden until
  they are opened.
- **Page config.** `/_page/<page>/config` serves the part of the app's config
  that is one page, as if that page were a whole app: `page_config`. It is
  cached and compressed.
- **From one page to another.** The pages are separate apps, so an event of one
  cannot fill the components of another. The values go through the server:
  `hand_over` keeps them for the page, and the shell clicks a hidden button of
  that page, which takes them (`receive`). The Gallery's "Copy to" buttons and
  the saved defaults (`modules/utils/live_defaults.py`) both use it.
- **Start.** Gradio builds the config and the app of the whole `Blocks` again
  every time a page is added. `built_once` makes it do so once.

## What it relies on

None of this is documented by Gradio. It was written against Gradio 6.32: after
changing the Gradio version, open the WebUI with `--pages` and check that the
pages load, switch, and that "Copy to" and "Save defaults" reach them.

| What | Where | If Gradio changes it |
| --- | --- | --- |
| Several `<gradio-app>` in one document, each loading `<src>/config` | the shell | the pages do not load |
| `window.gradio_config` is given to every app of the document; the shell sets it to `null` once the main app has it | the shell | every page shows the empty main page |
| The `<head>` of the app is added after the main app has its config | the shell | as above |
| `<gradio-app>` reads its attributes when it is created | the shell (`build`) | the pages load as embedded apps, or only when visible |
| A page is built when it has a `<main>` and its loading status (`.main > .wrap.default`) is gone | the shell (`build`) | the other pages are built late, or shown while building |
| The keys of the config (`page`, `pages`, `current_page`, `layout`, `connect_heartbeat`, ...) | `page_config` | the pages do not load |
| Gradio's user check, taken from its `/config` route | `serve` | the WebUI does not start with `--pages` |
| `Blocks.get_config_file` and `App.create_app` are what a page being added runs | `built_once` | the WebUI starts slower, or not at all with `--pages` |
| Every app sets the color scheme of the document when it loads | `build_page_js` in `modules/app.py` | the color scheme flickers or is lost |

Two things are done on purpose and are not Gradio's defaults:

- **No heartbeat for the pages.** Gradio keeps a connection open for every app
  to know when its window closes. With a page each, they would use the
  connections the browser allows and leave none for the events.
- **Events left out.** An event that runs when a page loads costs time even
  when it has nothing to do, so a page is only served such an event while it is
  needed (`optional_event`). The saved defaults use it.
