import asyncio

import pytest

from host_access import browser_cdp, browser_display_secret
from host_access.browser_session_state import BrowserSessionError


class Cdp:
    session_id = None

    def __init__(self, *, readonly=False, disabled=False, reveal=False, form=False, credentials=False,
                 buttons=()):
        self.nodes = {
            5: {"nodeName": "INPUT", "nodeId": 5, "backendNodeId": 77, "parentId": 6,
                "attributes": ["type", "password"] + (["value", "fixture"] if form else [])
                + (["readonly", ""] if readonly else []) + (["disabled", ""] if disabled else [])},
            6: {"nodeName": "DIV", "nodeId": 6, "parentId": 7, "attributes": []},
            7: {"nodeName": "FORM" if form else "BODY", "nodeId": 7, "parentId": 8, "attributes": []},
            8: {"nodeName": "HTML", "nodeId": 8, "frameId": "main"},
            4: {"nodeName": "#document", "nodeId": 4},
        }
        self.parents, self.found, self.asked = {5: 6, 6: 7, 7: 8, 8: 4}, {}, []
        self.reveal, self.form, self.credentials, self.buttons = reveal, form, credentials, buttons
        self.around = 6  # The element the buttons are in.
        self.hidden, self.markup, self.labelled, self.label_roots = [], {}, [], []  # Buttons hidden from assistive technology; ids a label is for.

    def tree(self):
        """Chrome's accessibility nodes: the elements above the field, and the buttons."""
        labels = (["Show secret"] if self.reveal else []) + list(self.buttons)
        buttons = [{"nodeId": f"b{n}", "ignored": False, "role": {"value": "button"}, "name": {"value": label}}
                   for n, label in enumerate(labels)]
        for n, node in enumerate(self.hidden, 900):
            self.markup[n] = self.nodes[n] = {"backendNodeId": n, **node}
            self.parents.setdefault(n, 6)
            buttons.append({"nodeId": f"b{n}", "ignored": True, "role": {"value": "none"}, "backendDOMNodeId": n,
                            "ignoredReasons": [{"name": "ariaHiddenSubtree", "value": {"value": True}}]})
        above = [{"nodeId": str(n), "backendDOMNodeId": n * 10, "role": {"value": "generic"},
                  "childIds": [str(child) for child, parent in self.parents.items() if parent == n]
                  + ([one["nodeId"] for one in buttons] if n == self.around else [])} for n in self.nodes if n not in (4, 5) and n < 900]
        return {one["nodeId"]: one for one in above + buttons}

    async def call(self, method, **params):
        if method == "DOM.describeNode":
            node = self.markup.get(params["backendNodeId"], {}) if "backendNodeId" in params else self.nodes[params["nodeId"]]
            return {"node": {k: v for k, v in node.items() if k != "parentId"}}
        if method == "Accessibility.getPartialAXTree":
            assert params["fetchRelatives"] is False
            return {"nodes": [self.tree()[str(params["nodeId"])]]}
        if method == "Accessibility.getChildAXNodes":
            assert params["frameId"] == "main"
            self.asked.append(params["id"])
            tree = self.tree()
            return {"nodes": [tree[one] for one in tree[params["id"]]["childIds"] if one in tree]}
        if method == "DOM.pushNodesByBackendIdsToFrontend":
            return {"nodeIds": params["backendNodeIds"]}
        if method == "DOM.querySelectorAll":
            selector = params["selector"]
            if selector.startswith("label"):
                self.label_roots.append(params["nodeId"])
                return {"nodeIds": [12 for one in self.labelled if selector == f'label[for="{one}"]']}
            if "one-time-code" in selector:
                return {"nodeIds": [10] if self.credentials else []}
            return {"nodeIds": [11] if self.form else []}
        return {
            "DOM.getDocument": {},
            "DOM.performSearch": {"searchId": "search", "resultCount": 1},
            "DOM.getSearchResults": {"nodeIds": [5]},
            "DOM.discardSearchResults": {},
            "Accessibility.enable": {},
            "Accessibility.disable": {},
        }[method]

    async def call_many(self, _session_id, method, params):
        return [await self.call(method, **one) for one in params]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{"readonly": True}, {"disabled": True}, {"reveal": True}],
                         ids=["readonly", "disabled", "reveal-sibling"])
async def test_display_secret_is_not_a_password_prompt(options):
    assert await browser_cdp._password_inputs(Cdp(**options)) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{"form": True, "reveal": True}, {"credentials": True, "reveal": True}, {}],
                         ids=["prefilled-form", "nearby-username", "empty-sign-in"])
async def test_sign_in_password_is_guarded(options):
    assert await browser_cdp._password_inputs(Cdp(**options)) == {77}


@pytest.mark.asyncio
async def test_slack_box_reveal_text_in_wrapper_is_not_a_prompt():
    class SlackBox(Cdp):
        def __init__(self):
            super().__init__()
            self.parents[6] = 9
            self.parents[9] = 7
            self.nodes[9] = {"nodeName": "DIV", "nodeId": 9, "parentId": 7, "attributes": []}
            self.nodes[5]["attributes"] += ["value", "fixture"]
            self.around, self.buttons = 9, ("Show", "Regenerate")

    assert await browser_cdp._password_inputs(SlackBox()) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    {"buttons": ("Show password",)},
    {"buttons": ("Show password", "Next")},
    {"readonly": True, "buttons": ("Sign in",)},
    {"reveal": True, "buttons": ("Continue",)},
    {"disabled": True, "buttons": ("Verify",)},
])
async def test_formless_sign_in_remains_guarded(options):
    assert await browser_cdp._password_inputs(Cdp(**options)) == {77}


@pytest.mark.parametrize("label", ["sign in", "LOG IN", "Next", "continue", "verify", "submit", "confirm"])
def test_enabled_sign_in_action_is_a_veto(label):
    assert browser_display_secret.sign_in_action({"name": {"value": label}})
    assert not browser_display_secret.sign_in_action({"name": {"value": label}, "properties": [
        {"name": "disabled", "value": {"value": True}},
    ]})


@pytest.mark.asyncio
async def test_readonly_password_in_sign_in_form_remains_guarded():
    assert await browser_cdp._password_inputs(Cdp(readonly=True, form=True)) == {77}


@pytest.mark.asyncio
async def test_missing_pushed_ancestry_keeps_field_guarded():
    cdp = Cdp(readonly=True)
    cdp.parents.clear()
    assert await browser_cdp._password_inputs(cdp) == {77}


@pytest.mark.asyncio
async def test_a_field_in_a_shadow_root_stays_guarded():
    cdp = Cdp(readonly=True)
    cdp.nodes[7]["nodeName"] = "#document-fragment"  # Chrome doesn't say which element holds it.
    del cdp.parents[7]
    assert await browser_cdp._password_inputs(cdp) == {77}


def _text(value):
    return {"nodeName": "#text", "nodeType": 3, "nodeValue": value}


def _tag(name, *children, **attributes):
    return {"nodeName": name, "nodeType": 1, "children": list(children), "childNodeCount": len(children),
            "attributes": [one for name, value in attributes.items() for one in (name.replace("_", "-"), value)]}


SIGN_IN = _text("Sign in")
HIDDEN_AND_GUARDED = {
    "text": _tag("BUTTON", _tag("SPAN", SIGN_IN)),
    "its-label": _tag("BUTTON", _text("x"), aria_label="Next"),
    "title": _tag("BUTTON", title="Continue"),
    "input": _tag("INPUT", type="Submit", value="Continue"),
    "role": _tag("DIV", _text("Verify"), role="button"),
    "named-by-another-element": _tag("BUTTON", _text("x"), aria_labelledby="n"),
    "a-label-for-it": _tag("BUTTON", _text("x"), id="labelled"),
    "image": _tag("BUTTON", _tag("IMG", alt="Sign in")),
    "line-break": _tag("BUTTON", _text("Sign\n   in")),
    "split-with-spaces": _tag("BUTTON", _tag("SPAN", _text("Sign")), _text(" "), _tag("SPAN", _text("in"))),
    "two-blocks": _tag("BUTTON", _tag("DIV", _text("Sign")), _tag("DIV", _text("in"))),
    "a-part-not-shown": _tag("BUTTON", _text("Sign "), _tag("I", _text("up or ")), _text("in")),
    "unnamed-submit": _tag("INPUT", type="submit"),
    "slot": _tag("BUTTON", _tag("SLOT")),
    "from-css": {**_tag("BUTTON"), "pseudoElements": [{"nodeName": "::before"}]},
    "in-its-own-shadow-root": {**_tag("X-BUTTON", role="button"), "shadowRoots": [{"nodeName": "#document-fragment"}]},
}
HIDDEN_AND_NOT_GUARDED = {
    "copy": _tag("BUTTON", _tag("SPAN", _text("Copy"))),
    "copy-input": _tag("INPUT", type="button", value="Copy"),
    "copy-with-an-id": _tag("BUTTON", _text("Copy"), id="other"),
    "its-label-wins": _tag("BUTTON", _text("x"), id="labelled", aria_label="Copy"),
    "icon": _tag("BUTTON", _tag("svg", _tag("path"))),
    "words-that-hold-one": _tag("BUTTON", _text("Nextcloud")),
    "not-a-button": _tag("P", SIGN_IN),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden, guarded", [(one, True) for one in HIDDEN_AND_GUARDED.values()] + [(one, False) for one in HIDDEN_AND_NOT_GUARDED.values()],
                         ids=[*HIDDEN_AND_GUARDED, *HIDDEN_AND_NOT_GUARDED])
async def test_a_button_hidden_from_assistive_technology_guards_unless_it_plainly_says_something_else(hidden, guarded):
    cdp = Cdp(readonly=True)
    cdp.hidden, cdp.labelled = [hidden], ["labelled"]
    assert await browser_cdp._password_inputs(cdp) == ({77} if guarded else set())


@pytest.mark.asyncio
@pytest.mark.parametrize("holder, label, guarded", [
    ("LABEL", None, True), ("DIV", None, False), ("#document-fragment", None, False), ("#document-fragment", "own", True), ("nowhere", None, True)])
async def test_a_hidden_button_that_a_label_could_name_keeps_the_field_guarded(holder, label, guarded):
    cdp = Cdp(readonly=True)
    cdp.hidden, cdp.labelled = [_tag("BUTTON", _text("x"), id="own")], [label]
    cdp.nodes[9] = {"nodeName": holder, "nodeId": 9, "attributes": []}
    cdp.parents |= {900: 9} | ({9: 6} if holder in {"LABEL", "DIV"} else {})
    assert await browser_cdp._password_inputs(cdp) == ({77} if guarded else set())
    if label:
        assert cdp.label_roots == [9]


@pytest.mark.asyncio
async def test_a_show_button_hidden_from_assistive_technology_does_not_make_a_field_a_display_secret():
    cdp = Cdp()
    cdp.hidden = [_tag("BUTTON", _text("Show"))]
    assert await browser_cdp._password_inputs(cdp) == {77}


@pytest.mark.asyncio
async def test_a_document_that_does_not_say_its_frame_keeps_the_field_guarded():
    cdp = Cdp(readonly=True)
    del cdp.nodes[8]["frameId"]
    assert await browser_cdp._password_inputs(cdp) == {77}
    assert not cdp.asked


@pytest.mark.asyncio
async def test_a_part_that_goes_away_while_it_is_read_keeps_the_field_guarded():
    class Going(Cdp):
        async def call_many(self, session_id, method, params):
            answers = await super().call_many(session_id, method, params)
            return [None for _ in answers] if method == "Accessibility.getChildAXNodes" else answers

    assert await browser_cdp._password_inputs(Cdp(readonly=True)) == set()
    assert await browser_cdp._password_inputs(Going(readonly=True)) == {77}


@pytest.mark.asyncio
async def test_what_is_under_an_element_is_read_once_in_a_check_and_is_not_kept_or_told(caplog):
    class Levels(Cdp):
        def __init__(self):
            super().__init__(readonly=True, buttons=("Copy",))
            self.parents |= {6: 9, 9: 10, 10: 7}
            self.nodes |= {n: {"nodeName": "DIV", "nodeId": n, "attributes": []} for n in (9, 10)}

        def tree(self):
            nodes = super().tree()
            nodes["6"] |= {"name": {"value": "typed-7319"}, "value": {"value": "typed-7319"}}
            return nodes

    caplog.set_level("DEBUG")
    cdp = Levels()
    secrets_shown = browser_display_secret.DisplaySecrets(cdp)
    assert await secrets_shown.holds(cdp.nodes[5])
    assert sorted(cdp.asked) == ["10", "6", "9"]
    assert "typed-7319" not in caplog.text + repr(vars(secrets_shown))
    with pytest.raises(BrowserSessionError) as said:
        cdp.call_many = _nothing
        await secrets_shown._each("DOM.describeNode", [{"nodeId": 6}])
    assert "typed-7319" not in str(said.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["link", "emphasis"])
@pytest.mark.parametrize("markup, asked", [
    (_tag("A", _text("a link")), False),
    (_tag("A", _tag("svg", _tag("path")), _tag("SPAN", _tag("B", _text("a"))), {"nodeType": 8, "nodeName": "#comment"}, _text("link")), False),
    ({}, True), ({"childNodeCount": 2}, True), (_tag("A", {"nodeName": "SPAN", "nodeType": 1, "childNodeCount": 1}), True),
    (_tag("A", _tag("BUTTON", _text("Sign in"))), True), (_tag("A", _tag("SPAN", _text("Sign in"), role="button")), True),
    (_tag("SLOT"), True), (_tag("SLOT", _text("words")), True), (_tag("IFRAME", _text("words")), True),
    (_tag("A", _tag("X-BUTTON", _text("Sign in"))), True), (_tag("A", _tag("SLOT")), True), (_tag("A", _tag("IMG", usemap="#m")), True),
    (_tag("A", _tag("SPAN", aria_owns="elsewhere")), True), (_tag("A", _text("a")) | {"attributes": ["aria-owns", "elsewhere"]}, True),
    (_tag("A", _text("a")) | {"shadowRoots": [{"nodeName": "#document-fragment"}]}, True),
    (_tag("A", _tag("SPAN") | {"shadowRoots": [{"nodeName": "#document-fragment"}]}), True),
    (_tag("A", _tag("I") | {"pseudoElements": [{"nodeName": "::before", "pseudoType": "before"}]}), False),
    (_tag("A", _tag("DIV") | {"pseudoElements": [{"nodeName": "::scroll-button", "pseudoType": "scroll-button"}]}), True),
], ids=["text", "plain", "nothing-told", "not-read", "not-all-read", "button", "button-role", "empty-slot", "slot-with-text", "frame-with-text", "own-element", "slot", "map", "one-owns", "owns",
        "shadow-root", "one-shadow-root", "drawn-text", "drawn-button"])
async def test_only_an_element_whose_markup_can_hold_no_button_is_not_asked_what_is_under_it(role, markup, asked):
    class Link(Cdp):
        def tree(self):
            nodes = super().tree()
            link = {"nodeId": "link", "backendDOMNodeId": 500, "role": {"value": role}, "childIds": ["b0"]}
            nodes["6"]["childIds"] = ["link"]
            return nodes | {"link": link}

    cdp = Link(readonly=True, buttons=("Sign in",))
    cdp.markup[500] = markup
    assert await browser_cdp._password_inputs(cdp) == ({77} if asked else set())
    assert ("link" in cdp.asked) == asked


async def _nothing(_session_id, _method, params):
    return [None] * len(params)


@pytest.mark.asyncio
async def test_many_questions_are_asked_in_lots_with_a_turn_for_other_work_after_each():
    turns, lots = [], []

    class Counting(Cdp):
        async def call_many(self, _session_id, _method, params):
            lots.append((len(params), len(turns)))
            return [{"id": one["id"]} if one["id"] != self.gone else None for one in params]

    async def other_work():
        while True:
            turns.append(1)
            await asyncio.sleep(0)

    cdp = Counting()
    cdp.gone = None
    asked = [{"id": n} for n in range(1_200)]
    working = asyncio.create_task(other_work())
    try:
        assert await browser_display_secret.DisplaySecrets(cdp)._each("DOM.describeNode", asked) == asked
        assert [size for size, _ in lots] == [500, 500, 200]
        assert lots[0][1] < lots[1][1] < lots[2][1]
        cdp.gone = 700  # One unanswered question in a later lot still fails the whole read.
        with pytest.raises(BrowserSessionError):
            await browser_display_secret.DisplaySecrets(cdp)._each("DOM.describeNode", asked)
    finally:
        working.cancel()
