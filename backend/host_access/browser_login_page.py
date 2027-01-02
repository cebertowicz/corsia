"""The page half of a saved fill: find the sign-in form, check where it sends, type into it, submit it; or, for
a saved item, check the one field the agent named and where its form sends, and fill it (`item_field`,
`fill_item`).

browser_login_fill and browser_item_fill decide whether to fill and read the saved value; this module never names
a saved-value reader and receives the value only as an argument to `type_values` or `fill_item`, where it lives in
locals and in one CDP message.
Every connection here is a CdpClient or a frame session on one: its socket logs nothing and its errors carry no
protocol text, so neither a frame nor an error message can hold the value. All page work runs in an isolated
world (C5), so no page script sees the elements chosen or the value except through the field itself, and every DOM property
read goes through the prototype's own getter, so an element named "action" inside a form can't stand in for
the form's action. Everything this module returns is a fixed status, never page text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from host_access import browser_cdp_frames, browser_login_frames
from host_access.browser_cdp import CdpClient
from host_access.browser_cdp_input import input_call
from host_access.browser_domain import registrable_domain
from host_access.browser_login_requests import Requests  # noqa: F401 - the fill's request watch, named here
from host_access.browser_session_state import BrowserSessionError
from host_access.browser_shown import SHOWN

PAGE_CHECK_FAILED = "This page couldn't be checked"
_WORLD = "corsia-saved-login"
# listing_origin's answer when the page's own address chooses the usernames listed.
PAGE_ADDRESS = "page"


# Shared by every script below: the prototypes' own getters, and the submit button, action and method of a form. The
# action and the method each cover every way the browser can send the form: by the form's own action and method
# (form.submit(), requestSubmit() with no button, Enter with no submit button, a button that declares neither) or by
# any submit button that declares a formaction or a formmethod, wherever it stands among the buttons. The action is
# every place the form can send, one per line: the URL parser drops line breaks, so only a value that doesn't parse
# keeps one, and the browser sends nothing to such a value. The buttons are every one whose form owner is the form, not
# form.elements, which leaves out image buttons (<input type=image>) though they send the form. The method is 'get'
# when any send path is GET, so such a form is refused;
# otherwise the declared methods joined, '' when nothing declares one. A form that declares nothing is usually sent
# by the page's own script (a two-step sign-in in a single-page app), and the method getter's 'get' default would
# refuse every one.
_HELPERS = r"""
const own = (proto, name) => Object.getOwnPropertyDescriptor(proto, name).get;
const I = HTMLInputElement.prototype, B = HTMLButtonElement.prototype, F = HTMLFormElement.prototype;
const type = own(I, 'type'), owner = own(I, 'form'), elements = own(F, 'elements'), formAction = own(F, 'action');
const declares = (el, name) => Element.prototype.hasAttribute.call(el, name);
// A form's controls and a document's named elements can stand in for their methods (a control named getRootNode,
// an <img name=querySelectorAll>), so the document and shadow-root methods are read through their prototypes too.
const root = el => Node.prototype.getRootNode.call(el);
const DOC = scope => scope instanceof Document ? Document.prototype : ShadowRoot.prototype;
const all = (scope, selector) => DOC(scope).querySelectorAll.call(scope, selector);
const focusedIn = scope => own(DOC(scope), 'activeElement').call(scope);
const submits = el => el instanceof HTMLButtonElement ? own(B, 'type').call(el) === 'submit'
  : el instanceof HTMLInputElement && ['submit', 'image'].includes(type.call(el));
const controls = form => [...all(root(form), 'button, input')]
  .filter(el => (el instanceof HTMLButtonElement || el instanceof HTMLInputElement)
    && (el instanceof HTMLButtonElement ? own(B, 'form') : owner).call(el) === form);
const submitter = form => form && controls(form).find(submits) || null;
const action = form => {
  if (!form) return '';
  return [...new Set([formAction.call(form), ...controls(form)
    .filter(el => submits(el) && declares(el, 'formaction'))
    .map(el => own(el instanceof HTMLButtonElement ? B : I, 'formAction').call(el))])].join('\n');
};
const method = form => {
  if (!form) return '';
  const all = [declares(form, 'method') ? own(F, 'method').call(form) : '', ...controls(form)
    .filter(el => submits(el) && declares(el, 'formmethod'))
    .map(el => own(el instanceof HTMLButtonElement ? B : I, 'formMethod').call(el))];
  return all.includes('get') ? 'get' : all.join(',');
};
const same = kept => kept && kept.field.isConnected && type.call(kept.field) === 'password'
  && owner.call(kept.field) === kept.form && action(kept.form) === kept.action && method(kept.form) === kept.method;
// A form that declares no method of its own is sent by GET by whatever uses the form's method (form.submit(),
// requestSubmit() with no button, Enter with no submit button, a button that declares no formmethod), which would put
// a filled value in the page address. Before a fill types into such a form, the form is made to declare POST, so each
// of those sends leaves by POST; a button that declares GET already made method() refuse the form. False when the
// form can't be made to declare it; the fill then types nothing.
const post = form => { if (!form || declares(form, 'method')) return true;
  Element.prototype.setAttribute.call(form, 'method', 'post'); return own(F, 'method').call(form) === 'post'; };
"""

# Finds the one shown password field in this frame (browser_shown: never one the person can't see) and keeps it, its
# form and its username field in this isolated world. Returns counts and the form's resolved actions and method only.
_FIND = "(() => {" + _HELPERS + "const shown = " + SHOWN + ";" + r"""
const shadow = own(Element.prototype, 'shadowRoot');
const inputs = scope => { const found = [...all(scope, 'input')].filter(el => el instanceof HTMLInputElement);
  for (const host of all(scope, '*')) { const inner = shadow.call(host); if (inner) found.push(...inputs(inner)); }
  return found; };
globalThis.__corsiaFill = null;
const passwords = inputs(document).filter(el => type.call(el) === 'password' && shown(el));
const named = el => /(^|\s)username(\s|$)/i.test(el.getAttribute('autocomplete') || '');
if (passwords.length !== 1) return {passwords: passwords.length,
  users: inputs(document).filter(el => shown(el) && (type.call(el) === 'email' || named(el))).length};
const field = passwords[0], form = owner.call(field);
const scope = form ? [...elements.call(form)].filter(el => el instanceof HTMLInputElement) : inputs(root(field));
const usable = scope.filter(el => ['text', 'email'].includes(type.call(el)) && shown(el) && !el.disabled && !el.readOnly);
const before = usable.filter(el => field.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_PRECEDING);
const user = usable.find(named) || usable.find(el => type.call(el) === 'email') || before[before.length - 1] || null;
const kept = globalThis.__corsiaFill = {field, form, user, action: action(form), method: method(form)};
return {passwords: 1, form: !!form, user: !!user, action: kept.action, method: kept.method,
  fresh: /(^|\s)new-password(\s|$)/i.test(field.getAttribute('autocomplete') || '')};
})()"""

# Types the username, then the password, each only while its field is still what was checked.
_TYPE = "function (user, text) {" + _HELPERS + r"""
const kept = globalThis.__corsiaFill;
const set = Object.getOwnPropertyDescriptor(I, 'value').set;
const put = (el, value, check) => { el.focus(); if (!check()) return false; set.call(el, value);
  for (const name of ['input', 'change']) el.dispatchEvent(new Event(name, {bubbles: true})); return true; };
if (!same(kept) || !post(kept.form)) return 'changed';
kept.method = method(kept.form);
if (kept.user && user !== null && kept.user.isConnected)
  put(kept.user, user, () => ['text', 'email'].includes(type.call(kept.user)));
if (!put(kept.field, text, () => same(kept))) return 'changed';
return 'typed';
}"""

# Submits the way the form does: Enter in a focused top-frame field, else the form's own submit button, else (a frame
# whose sign-in has no submit button, as some sign-in widgets have no <form>) Enter in the focused field, which
# `submit` sends only once the top page's focus is checked to be on this frame too.
_SUBMIT = "function () {" + _HELPERS + r"""
const kept = globalThis.__corsiaFill;
if (!same(kept)) return 'changed';
kept.field.focus();
const focused = focusedIn(root(kept.field)) === kept.field;
if (window === window.top && focused) return 'enter';
const button = submitter(kept.form);
if (button && !button.disabled) { HTMLElement.prototype.click.call(button); return 'clicked'; }
return window !== window.top && focused && !button ? 'enter' : 'unsubmitted';
}"""

# The top document's focused element, read through the prototype's own getter in an isolated world.
_TOP_FOCUS = "Object.getOwnPropertyDescriptor(Document.prototype, 'activeElement').get.call(document)"


@dataclass(frozen=True)
class SignInForm:
    """Where the checked field is: its frame's isolated world, whether that frame is the top one, the session
    that reaches the frame (None: the page's own; a frame of another site is reached only through its own), the
    frame's id, and whether the field says it takes a new password (autocomplete new-password: a sign-up)."""

    context: int
    top: bool
    session: Any = field(default=None, repr=False, compare=False)
    frame_id: str | None = field(default=None, compare=False)
    new_password: bool = False


def frames(tree: dict) -> list[tuple[dict, bool]]:
    """Every frame in a Page.getFrameTree result, top first, each with whether it is the top frame."""
    found, pending = [], [(tree.get("frameTree") or {}, True)]
    while pending:
        node, top = pending.pop(0)
        frame = node.get("frame")
        if isinstance(frame, dict):
            found.append((frame, top))
        pending.extend((child, False) for child in node.get("childFrames") or [] if isinstance(child, dict))
    return found


async def find_form(cdp: CdpClient, site_origin: str, normalize) -> SignInForm | str:
    """The one shown password field on the page, checked for C5 and C7; a refusal key when there isn't one.

    Every frame counts, in the page's process or another's; the field's own frame must show up its whole chain and
    be on exactly the saved origin. `normalize` is saved_logins.normalized_site; the field's frame origin is its
    security origin from Page.getFrameTree.
    """
    found = [entry for entry in await _frame_answers(cdp) if entry[2]["passwords"]]
    if sum(answer["passwords"] for *_, answer in found) != 1:
        return "no_field"
    frame, context, answer = found[0]
    if not frame.shown:
        return "hidden_frame"
    origin = https_url(frame.origin)
    if origin is None:
        return "http_frame"
    try:
        if normalize(origin) != site_origin:
            return "frame_origin"
    except ValueError:
        return "frame_origin"
    if answer.get("form") and (refusal := _action_refusal(answer.get("action"), site_origin)) is not None:
        return refusal
    # A form that declares GET would put the password in the page address, and so in history and the server's logs.
    if answer.get("form") and answer.get("method") == "get":
        return "get_form"
    return SignInForm(context, frame.top, frame.session, frame.id, answer.get("fresh") is True)


async def _frame_answers(cdp: CdpClient) -> list[tuple[browser_login_frames.Frame, int, dict]]:
    """_FIND's answer in each frame, each frame once, through the session whose isolated world reaches it."""
    found: list[tuple[browser_login_frames.Frame, int, dict]] = []
    reached: set[str] = set()
    for frame in await browser_login_frames.page_frames(cdp):
        if frame.id in reached:
            continue
        try:
            world = await frame.session.call("Page.createIsolatedWorld", frameId=frame.id, worldName=_WORLD,
                                             grantUniveralAccess=False)
            context = world.get("executionContextId")
            answer = await _value(frame.session, "Runtime.evaluate", expression=_FIND, contextId=context,
                                  returnByValue=True)
        except BrowserSessionError:
            continue  # Another process renders this frame; its own session reaches it.
        reached.add(frame.id)
        if isinstance(answer, dict) and isinstance(answer.get("passwords"), int) and isinstance(context, int):
            found.append((frame, context, answer))
    await browser_cdp_frames.hear_crash(cdp)  # Fails if a frame skipped above had crashed.
    return found


async def listing_origin(cdp: CdpClient) -> str | None:
    """Whose saved logins an agent is shown on this page: the https origin of the one frame holding its shown
    password fields; with none, of the one frame holding its shown username fields.

    PAGE_ADDRESS when the page's own address chooses (those fields are in the top document, or none were found);
    None when nothing may be listed (that frame isn't https, or they are in more than one frame). A frame's field
    never lists the page's site.
    """
    answers = await _frame_answers(cdp)
    holding = [entry for entry in answers if entry[2]["passwords"]]
    if not holding:
        holding = [entry for entry in answers if isinstance(entry[2].get("users"), int) and entry[2]["users"]]
    if not holding or all(frame.top for frame, *_ in holding):
        return PAGE_ADDRESS
    return https_url(holding[0][0].origin) if len(holding) == 1 else None


def https_url(url: object) -> str | None:
    """The URL when it is https, else None: the one https check of a fill (a test admits its http fixture here)."""
    return url if isinstance(url, str) and url.startswith("https://") else None


def _action_refusal(action: object, site_origin: str) -> str | None:
    """None when every place a form can send (its resolved actions, one per line) is https on the saved site's
    registrable domain, else its refusal key: 'form_action' when any is another site, else 'insecure_action' for the
    saved site without https."""
    if not isinstance(action, str):
        return "form_action"
    found = {_one_action_refusal(place, site_origin) for place in action.split("\n")}
    return "form_action" if "form_action" in found else "insecure_action" if "insecure_action" in found else None


def _one_action_refusal(action: str, site_origin: str) -> str | None:
    try:
        host = urlsplit(action).hostname
        site = urlsplit(site_origin).hostname
    except ValueError:
        return "form_action"
    if not host or registrable_domain(host) != registrable_domain(site or ""):
        return "form_action"
    return None if https_url(action) else "insecure_action"


async def type_values(cdp: CdpClient, form: SignInForm, username: str | None, text: str) -> str:
    """Type the username and the saved value into the checked fields: 'typed', or 'changed' when they moved."""
    status = await _value(form.session or cdp, "Runtime.callFunctionOn", functionDeclaration=_TYPE,
                          executionContextId=form.context, arguments=[{"value": username}, {"value": text}], returnByValue=True)
    return status if status in {"typed", "changed"} else "changed"


async def submit(cdp: CdpClient, form: SignInForm) -> str:
    """Submit the form the way it submits: 'enter', 'clicked', 'changed' or 'unsubmitted'.

    In a frame, Enter is pressed only when the frame has no submit button, the field holds the frame's focus, and the
    frame is the top frame's child whose element holds the top document's focus (`_top_focus_on`), so the page's key
    reaches that field; anywhere else it is 'unsubmitted'."""
    status = await _value(form.session or cdp, "Runtime.callFunctionOn", functionDeclaration=_SUBMIT,
                          executionContextId=form.context, returnByValue=True)
    if status == "enter" and not form.top and not await _top_focus_on(cdp, form.frame_id):
        status = "unsubmitted"
    if status == "enter":
        for kind in ("keyDown", "keyUp"):
            await input_call(cdp, "Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter",
                           windowsVirtualKeyCode=13, **({"text": "\r"} if kind == "keyDown" else {}))
    return status if status in {"enter", "clicked", "changed", "unsubmitted"} else "unsubmitted"


async def _top_focus_on(cdp: CdpClient, frame_id: str | None) -> bool:
    """Whether the page's Enter would reach `frame_id`'s focused field: the top document's focused element is that
    frame's own element, which also makes it a child of the top frame. (The top frame tree doesn't list a frame another
    process renders, so the owner element is compared instead.) Anything unread is False."""
    try:
        root = (await cdp.call("Page.getFrameTree")).get("frameTree") or {}
        top_id = (root.get("frame") or {}).get("id")
        if not isinstance(frame_id, str) or not isinstance(top_id, str) or frame_id == top_id:
            return False
        owner = (await cdp.call("DOM.getFrameOwner", frameId=frame_id)).get("backendNodeId")
        world = await cdp.call("Page.createIsolatedWorld", frameId=top_id, worldName=_WORLD,
                               grantUniveralAccess=False)
        found = await cdp.call("Runtime.evaluate", expression=_TOP_FOCUS, contextId=world.get("executionContextId"))
        object_id = (found.get("result") or {}).get("objectId")
        if found.get("exceptionDetails") is not None or not isinstance(object_id, str):
            return False
        try:
            focused = ((await cdp.call("DOM.describeNode", objectId=object_id)).get("node") or {}).get("backendNodeId")
        finally:
            await cdp.call("Runtime.releaseObject", objectId=object_id)
    except BrowserSessionError:
        return False
    return isinstance(owner, int) and owner == focused


# Reads the field an agent named for a saved item: whether it is a password or text input, and its form's resolved
# action and method. Returns nothing else: never the field's value.
_ITEM_CHECK = "function () {" + _HELPERS + r"""
if (!(this instanceof HTMLInputElement) || !['password', 'text'].includes(type.call(this))) return {field: false};
const form = owner.call(this);
return {field: true, kind: type.call(this), form: !!form, action: action(form), method: method(form)};
}"""

# Fills the saved item's value into the checked field, only while it is still the field that was checked.
_ITEM_FILL = "function (text, kind, sends, how) {" + _HELPERS + r"""
const still = () => this.isConnected && type.call(this) === kind && action(owner.call(this)) === sends
  && method(owner.call(this)) === how;
if (!still()) return 'changed';
this.focus();
if (!still() || !post(owner.call(this))) return 'changed';
Object.getOwnPropertyDescriptor(I, 'value').set.call(this, text);
for (const name of ['input', 'change']) this.dispatchEvent(new Event(name, {bubbles: true}));
return 'typed';
}"""


@dataclass(frozen=True)
class ItemField:
    """The checked field for a saved item: its object in our isolated world, its type, and its form's action and
    method as they were checked."""

    object_id: str
    kind: str
    action: str
    method: str


async def field_frame(cdp, frame_id: str | None) -> tuple[str | None, str | None]:
    """The id and https origin of the frame holding a located field (the target's main frame when `frame_id` is
    None), from Page.getFrameTree as find_form reads it; the origin is None when that frame isn't https."""
    found = [frame for frame, top in frames(await cdp.call("Page.getFrameTree"))
             if (top if frame_id is None else frame.get("id") == frame_id)]
    if len(found) != 1:
        return None, None
    return found[0].get("id"), https_url(found[0].get("securityOrigin"))


async def item_field(cdp, frame_id: str | None, node: int, site_origin: str, normalize) -> ItemField | str:
    """Check the field an agent named for a saved item to be filled on `site_origin`; a refusal key when it may not be.

    The field's frame must be https on exactly that origin (`normalize` is saved_logins.normalized_site), the field
    a password or text input, and its form, if any, must send securely to that site and not by GET.
    """
    frame, origin = await field_frame(cdp, frame_id)
    if origin is None:
        return "http_frame"
    try:
        if normalize(origin) != site_origin:
            return "frame_origin"
    except ValueError:
        return "frame_origin"
    world = await cdp.call("Page.createIsolatedWorld", frameId=frame, worldName=_WORLD, grantUniveralAccess=False)
    resolved = await cdp.call("DOM.resolveNode", backendNodeId=node, executionContextId=world.get("executionContextId"))
    object_id = (resolved.get("object") or {}).get("objectId")
    if not isinstance(object_id, str):
        raise BrowserSessionError(PAGE_CHECK_FAILED)
    answer = await _value(cdp, "Runtime.callFunctionOn", functionDeclaration=_ITEM_CHECK, objectId=object_id,
                          returnByValue=True)
    if not isinstance(answer, dict) or not answer.get("field"):
        return "not_field"
    if answer.get("form") and (refusal := _action_refusal(answer.get("action"), site_origin)) is not None:
        return refusal
    if answer.get("form") and answer.get("method") == "get":
        return "get_form"
    return ItemField(object_id, str(answer.get("kind")), str(answer.get("action")), str(answer.get("method")))


async def fill_item(cdp, field: ItemField, text: str) -> str:
    """Fill the saved item's value into the checked field: 'typed', or 'changed' when it moved or changed."""
    status = await _value(cdp, "Runtime.callFunctionOn", functionDeclaration=_ITEM_FILL, objectId=field.object_id,
                          arguments=[{"value": text}, {"value": field.kind}, {"value": field.action},
                                     {"value": field.method}], returnByValue=True)
    return status if status in {"typed", "changed"} else "changed"


async def _value(cdp: Any, method: str, **params: object) -> object:
    result = await cdp.call(method, **params)
    if result.get("exceptionDetails") is not None:
        raise BrowserSessionError(PAGE_CHECK_FAILED)
    return (result.get("result") or {}).get("value")


async def linked_windows(browser: CdpClient, target_id: str) -> bool:
    """Whether the page can reach, or be reached by, another window through an opener (a popup's script)."""
    targets = (await browser.call("Target.getTargets")).get("targetInfos") or []
    pages = [info for info in targets if isinstance(info, dict) and info.get("type") == "page"]
    return any(info.get("targetId") == target_id and info.get("canAccessOpener") or
               info.get("openerId") == target_id and info.get("canAccessOpener") for info in pages)
