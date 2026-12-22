# Giving an agent its own pages

An agent can draw its own workspace, its tile on the Today page and its Markdown export.
The code, templates and styles live in the agent's repository, so changing how Job Scout
looks means changing and rebuilding Job Scout only. An agent without pages works too: it
gets the default workspace (latest report, history, profile) from the same data.

## Who does what

| The agent | The platform |
| --- | --- |
| Names its tabs, stages and the data each page needs | Signs people in, and owns reports, runs, ratings, tracking and profiles |
| Turns that data into HTML with the shared kit | Sends the data, cleans the HTML, puts the frame around it |
| Points its forms at the platform's addresses | Checks and saves what the forms send |

The platform treats an agent's HTML as outside input. Scripts, event handlers, inline
styles, frames and links that are not ordinary web links are removed, and a form may post
only to `/services/{its own id}/…`. Form protection is added after cleaning, so the agent
never sees the token. A strict content security policy backs this up in the browser.

If the agent does not answer within 8 seconds (3 for a tile), the page is drawn with the
default workspace and says so. Other services are not affected.

## A minimal example

```python
from agentic_sdk.ui import Attention, ServiceUI, Stage, Tab, Widget

ui = ServiceUI(
    "my_agent.ui",  # the package with templates/ (and ui.css)
    tabs=(Tab("today", "Today"), Tab("profile", "Profile")),
    widget_sizes=("s", "m"),
    stages={"collect_and_report": (Stage("collecting", "Collect", "Read the feeds."),)},
)


@ui.view("today", needs=("report", "runs"))
def today(ctx):
    return ui.render(ctx, "today.html", report=ctx.report)


@ui.view("profile", needs=("config",))
def profile(ctx):
    return ui.render(ctx, "profile.html")


@ui.widget(needs=("filled_report",))
def widget(ctx, size):
    html = ui.render(ctx, "widget.html", size=size)
    return Widget(html, [Attention(text="A source failed.", link="See it")])


spec = AgentSpec(..., ui=ui)
```

A view may be `async` and may read the agent's own database (Job Scout's Companies tab
does). `@ui.markdown` is optional and replaces the plain Markdown export.

`@ui.digest` is optional too. It writes the recap a service sends to Telegram from
`ctx.report`, as lines with the tags Telegram knows (`<b>`, `<i>`, `<a>`, `<code>`), and names
the items that get a numbered Save button. `agentic_sdk.ui.digest` has the building blocks.
Without it, or when the agent is down, the platform sends a plain recap: the count, the top
three and what could not be read.

`message=Message(operation="analyze_posting", help="Send a link to a job posting.")` says
what a plain message to the service's bot starts: the operation gets the link in the message
as `url`, or a long text as `text`.

`ServiceUI` also takes `stylesheet="ui.css"` for layout the kit does not have,
`secrets=(Secret(...),)` for optional keys to ask for on the Connections page, and
`private_config=("profile.resume",)` for fields kept out of the YAML editor.

## What a view can ask for

| Need | On `ctx` |
| --- | --- |
| `report` | `ctx.report`: the run in `?run=`, else the newest of the primary operation |
| `filled_report` | `ctx.filled_report`: the newest report that found something |
| `runs` | `ctx.runs`, newest first, with counts and the funnel; `ctx.hidden_runs` |
| `saved` | `ctx.saved`: items saved or rated |
| `tracking` | `ctx.tracking`: items on the tracker, with notes and deadlines |
| `config` | `ctx.cfg("profile.label")`; `ctx.errors` after a rejected save |

Ask only for what the page uses; the platform does not load the rest. `ctx.feedback` is
always there for the items on the page, and for items they point at from a
`service_fields` key that ends in `_item_id`.

`ctx.url("tab", run=…, item=…)` makes links, `ctx.here` is the current address, and
`ctx.post(…)` makes form addresses. `ctx.when`, `ctx.ago` and `ctx.days_until` give local
times.

## Forms the platform understands

| Address (after `/services/{id}/`) | Fields |
| --- | --- |
| `run` | none |
| `operations/{operation}` | the operation's input |
| `items/{item}/feedback` | `rating` or `saved` (`1` or `0`) |
| `items/{item}/track` | `status`, optional `note`, `deadline` (a date; empty clears it) |
| `reports/{report}/hide`, `…/restore` | none |
| `profile` | `revision`, then one field per dotted path, for example `ranking.min_fit` |
| `list` | `path`, `value`, `action` (`add` or `remove`) for one entry of a list |

Add `next` with `ctx.here` to come back to the same place. Profile values are converted by
the agent's own configuration schema and validated by it; what the form does not send
stays as it is.

## The kit

`{% import "kit.html" as k %}` gives the shared pieces: `run_picker`, `feedback`, `score`,
`funnel`, `run_facts`, `status`, `empty`, and form fields that fill themselves from the
profile (`text`, `area`, `lines`, `pairs`, `range`, `integer`, `select`, `check`). Read
`ui/templates/kit.html` for their arguments.

A few rules keep pages working on a phone and without scripts:

- No `style=` attributes; the browser ignores them. Use the kit's classes or `ui.css`.
- A tile may use kit classes only: Today does not load an agent's stylesheet.
- `data-swap` on a link and `data-live` on a form update the page in place. Both still
  work as ordinary links and forms.
- `class="box desk"` is a list beside a reader. On a phone the list comes first, and an
  opened item (`desk open`) is a page of its own.
- Controls are at least 44 pixels high below 820 pixels wide.

## Trying it

`tests/test_ui.py` in either agent shows how to draw a page from made-up data without a
platform.
