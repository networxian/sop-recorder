"""Turn a click or keystroke into a readable step description using UI Automation."""
import logging
import re

import uiautomation as auto

log = logging.getLogger(__name__)

# UIA control type -> noun used in the step text ("" = just use the name).
NOUNS = {
    "ButtonControl": "button", "SplitButtonControl": "button", "MenuItemControl": "menu item",
    "TabItemControl": "tab", "HyperlinkControl": "link", "CheckBoxControl": "check box",
    "RadioButtonControl": "option", "ComboBoxControl": "drop-down", "EditControl": "field",
    "ListItemControl": "item", "TreeItemControl": "item", "DataItemControl": "item",
    "MenuBarControl": "menu", "MenuControl": "menu", "ToolBarControl": "toolbar",
    "SliderControl": "slider", "SpinnerControl": "spinner", "HeaderItemControl": "column header",
    "DocumentControl": "", "TextControl": "", "ImageControl": "", "PaneControl": "",
    "GroupControl": "", "CustomControl": "", "WindowControl": "window",
}
# Clicking a label or icon inside one of these really means clicking the parent.
CLICKABLE = {"ButtonControl", "SplitButtonControl", "MenuItemControl", "TabItemControl",
             "HyperlinkControl", "CheckBoxControl", "RadioButtonControl", "ListItemControl",
             "TreeItemControl", "DataItemControl", "ComboBoxControl", "HeaderItemControl"}
VERBS = {"click": "Click", "doubleclick": "Double-click", "rightclick": "Right-click",
         "middleclick": "Middle-click"}


def uia_thread():
    """Context manager: COM must be initialised on the thread that calls UIA."""
    return auto.UIAutomationInitializerInThread()


def _clean(text, limit=60):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _info(ctrl):
    if not ctrl:
        return {}
    ctype = ctrl.ControlTypeName
    if ctype in ("TextControl", "ImageControl"):
        parent = ctrl.GetParentControl()
        if parent and parent.ControlTypeName in CLICKABLE:
            ctrl, ctype = parent, parent.ControlTypeName
    info = {"name": _clean(ctrl.Name), "noun": NOUNS.get(ctype, "")}
    try:
        r = ctrl.BoundingRectangle
        info["rect"] = (r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    return info


def element_at(x, y):
    try:
        return _info(auto.ControlFromPoint(int(x), int(y)))
    except Exception:
        log.debug("UIA lookup failed at %s,%s", x, y, exc_info=True)
        return {}


def focused_element():
    try:
        ctrl = auto.GetFocusedControl()
        info = _info(ctrl)
        try:
            info["password"] = bool(ctrl.IsPassword)
        except Exception:
            info["password"] = False
        return info
    except Exception:
        log.debug("UIA focused lookup failed", exc_info=True)
        return {}


def _target(info, default_noun):
    name, noun = info.get("name"), info.get("noun") or default_noun
    if name and noun:
        return f"the **{name}** {noun}"
    if name:
        return f"**{name}**"
    return ""


def click_text(kind, info, window):
    verb = VERBS.get(kind, "Click")
    target = _target(info, "")
    if target:
        return f"{verb} {target}"
    if window:
        return f"{verb} in the **{_clean(window)}** window"
    return f"{verb} here"


def key_text(label):
    if label == "Win":
        return "Press the **Windows** key"
    return f"Press **{label}**"


def type_text(text, info, then_key):
    """text=None means "don't reveal what was typed"."""
    target = _target(info, "field") or "the field"
    if info.get("password"):
        s = f"Enter the password in {target}"
    elif text is not None:
        s = f'Type "{text}" in {target}'
    else:
        s = f"Type in {target}"
    if then_key:
        s += f" and press **{then_key}**"
    return s


def shot_text(window):
    return f"Review the **{_clean(window)}** window" if window else "Review the screen"
