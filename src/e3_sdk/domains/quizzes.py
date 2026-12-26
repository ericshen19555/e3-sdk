# Copyright (c) 2026 e3-sdk Contributors
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
# Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
# Licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0)
# Upstream commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
# Upstream source(s):
#   - src/features/quizzes/api.ts
#   - src/features/quizzes/review.ts
#   - src/features/quizzes/attempt.ts
#   - src/features/quizzes/questionHtml.ts
# Modifications:
#   - Ported strictly read-only quiz WS functions (excluding start/save/process
#     and mod_quiz_get_attempt_data) to Python using MoodleClient.
#   - Replaced DOMParser logic with BeautifulSoup4 for review and question HTML parsing.
#   - Ported pure attempt constants, blocker checks, navigation helpers, and grading math.

"""Read-only Moodle quiz APIs, review HTML parser, and pure quiz helpers."""

from __future__ import annotations

import copy
import re
import time
from typing import Any, Iterable, Sequence

from bs4 import BeautifulSoup, Tag

from e3_sdk.core.client import MoodleClient

SUPPORTED_QTYPES: frozenset[str] = frozenset(
    {
        "multichoice",
        "truefalse",
        "shortanswer",
        "numerical",
        "essay",
        "match",
        "randomsamatch",
        "gapselect",
        "ddwtos",
        "multianswer",
        "calculated",
        "calculatedsimple",
        "calculatedmulti",
        "description",
        "random",
    }
)

HANDLED_ACCESS_RULES: frozenset[str] = frozenset(
    {
        "quizaccess_openclosedate",
        "quizaccess_timelimit",
        "quizaccess_password",
        "quizaccess_numattempts",
        "quizaccess_delaybetweenattempts",
        "quizaccess_ipaddress",
        "quizaccess_securewindow",
        "quizaccess_offlineattempts",
    }
)

SEB_RULES: frozenset[str] = frozenset({"quizaccess_seb", "quizaccess_safebrowser"})

SKIPPED_FIELD_TYPES: frozenset[str] = frozenset(
    {"submit", "button", "reset", "image", "file"}
)

_GRADE_FRACTION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:out of|/)\s*(\d+(?:\.\d+)?)", re.IGNORECASE
)
_MARKED_OUT_OF_RE = re.compile(r"out of\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_PLACE_RE = re.compile(r"\bplace(\d+)\b")
_GROUP_RE = re.compile(r"\bgroup(\d+)\b")
_CHOICE_RE = re.compile(r"\bchoice(\d+)\b")
_PARTIAL_RE = re.compile(r"\bpartiallycorrect\b|\bpartial\b")
_INCORRECT_RE = re.compile(r"\bincorrect\b|\bwrong\b")
_CORRECT_RE = re.compile(r"\bcorrect\b|\bright\b")
_PENDING_RE = re.compile(r"\brequiresgrading\b|\bneedsgrading\b|\bcomplete\b")
_UNSUPPORTED_SELECTOR = (
    "input[type=file], .filemanager, canvas, object, embed, .ddarea, .droparea"
)
_CONTROL_CLASSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("input[type=radio]", ("radio", "radio-sm")),
    ("input[type=checkbox]", ("checkbox", "checkbox-sm")),
    ("input[type=text], input[type=number], input:not([type])", ("input", "input-sm")),
    ("select", ("select", "select-sm", "w-auto")),
    ("textarea", ("textarea", "w-full")),
    ("input[type=submit], button", ("btn", "btn-sm")),
)


def _normalize_quiz(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize nullable Moodle quiz fields without dropping original keys."""
    quiz = dict(raw)
    quiz["timeopen"] = int(raw.get("timeopen") or 0)
    quiz["timeclose"] = int(raw.get("timeclose") or 0)
    quiz["timelimit"] = int(raw.get("timelimit") or 0)
    quiz["attempts"] = int(raw.get("attempts") or 0)
    quiz["grade"] = float(raw["grade"]) if raw.get("grade") is not None else 0.0
    quiz["sumgrades"] = (
        float(raw["sumgrades"]) if raw.get("sumgrades") is not None else 0.0
    )
    quiz["navmethod"] = raw.get("navmethod") or None
    quiz["hasquestions"] = (
        bool(raw["hasquestions"]) if raw.get("hasquestions") is not None else None
    )
    if "visible" in raw and raw["visible"] is not None:
        quiz["visible"] = bool(raw["visible"])
    return quiz


def get_quizzes_by_courses(
    client: MoodleClient, course_ids: Sequence[int]
) -> dict[int, list[dict[str, Any]]]:
    """Fetch quizzes grouped by course ID using ``mod_quiz_get_quizzes_by_courses``."""
    ids = sorted({int(cid) for cid in course_ids})
    if not ids:
        return {}
    result = client.call("mod_quiz_get_quizzes_by_courses", {"courseids": ids})
    grouped: dict[int, list[dict[str, Any]]] = {cid: [] for cid in ids}
    for raw in result.get("quizzes") or []:
        quiz = _normalize_quiz(raw)
        cid = int(quiz["course"])
        grouped.setdefault(cid, []).append(quiz)
    return grouped


def get_user_attempts(
    client: MoodleClient,
    quiz_id: int,
    *,
    userid: int | None = None,
    status: str = "all",
) -> list[dict[str, Any]]:
    """Return a user's attempts for a quiz via ``mod_quiz_get_user_attempts``."""
    params: dict[str, Any] = {"quizid": int(quiz_id), "status": status}
    if userid is not None:
        params["userid"] = int(userid)
    result = client.call("mod_quiz_get_user_attempts", params)
    return list(result.get("attempts") or [])


def get_attempt_review(
    client: MoodleClient, attempt_id: int, *, page: int = -1
) -> dict[str, Any]:
    """Fetch a finished attempt's review via ``mod_quiz_get_attempt_review``.

    Strictly read-only: never calls ``mod_quiz_get_attempt_data`` (which moves
    the attempt's current page) or ``mod_quiz_view_attempt_review`` (which logs
    a review view).
    """
    return client.call(
        "mod_quiz_get_attempt_review", {"attemptid": int(attempt_id), "page": int(page)}
    )


def get_user_best_grade(
    client: MoodleClient, quiz_id: int, *, userid: int | None = None
) -> dict[str, Any]:
    """Fetch the user's best quiz grade via ``mod_quiz_get_user_best_grade``."""
    params: dict[str, Any] = {"quizid": int(quiz_id)}
    if userid is not None:
        params["userid"] = int(userid)
    return client.call("mod_quiz_get_user_best_grade", params)


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _text_of(el: Tag | None) -> str:
    if el is None:
        return ""
    return _collapse_ws(el.get_text(" ", strip=True))


def _class_str(el: Tag) -> str:
    classes = el.get("class")
    if isinstance(classes, list):
        return " ".join(str(c) for c in classes)
    return str(classes or "")


def _inner_html(el: Tag | None) -> str:
    if el is None:
        return ""
    return el.decode_contents().strip()


def _verdict_of_option_class(cls: str) -> str | None:
    if _PARTIAL_RE.search(cls):
        return "partial"
    if _INCORRECT_RE.search(cls):
        return "incorrect"
    if _CORRECT_RE.search(cls):
        return "correct"
    return None


def _verdict_of_question(cls: str) -> str:
    if _PARTIAL_RE.search(cls):
        return "partial"
    if _INCORRECT_RE.search(cls):
        return "incorrect"
    if _CORRECT_RE.search(cls):
        return "correct"
    if _PENDING_RE.search(cls):
        return "pending"
    return "unknown"


def _readable_text(el: Tag, *, no_answer: str = "(no answer)") -> str:
    """Convert an HTML fragment into readable plain text, spelling out images and inputs."""
    clone = copy.copy(el)
    # Re-parse so mutations never leak into the original tree.
    frag = BeautifulSoup(str(clone), "html.parser")
    for n in frag.select(".accesshide, .sr-only, script, style"):
        n.decompose()
    for img in frag.find_all("img"):
        alt = _collapse_ws(str(img.get("alt") or ""))
        img.replace_with(f"[Image: {alt}]" if alt else "[Image]")
    for ctrl in frag.select("input[type=text], input:not([type]), textarea"):
        if ctrl.name == "textarea":
            val = _collapse_ws(ctrl.get_text()) or str(ctrl.get("value") or "").strip()
        else:
            val = str(ctrl.get("value") or "").strip() or _collapse_ws(ctrl.get_text())
        ctrl.replace_with(f'"{val}"' if val else no_answer)
    for sel in frag.find_all("select"):
        picked = sel.find("option", selected=True)
        val = str(picked.get("value") or "") if picked is not None else ""
        label = _text_of(picked) if picked is not None else ""
        if picked is not None and val not in ("", "0") and label:
            sel.replace_with(f'"{label}"')
        else:
            sel.replace_with(no_answer)
    for block in frag.select("p, div, br, li, tr"):
        block.append("\n")
    lines = [_collapse_ws(line) for line in frag.get_text().split("\n")]
    return "\n".join(line for line in lines if line)


def _extract_selected_non_choice(root: Tag) -> list[str]:
    """Extract typed or selected answer values from non-choice question formulations."""
    selected: list[str] = []
    for ctrl in root.select("input[type=text], input:not([type]), textarea"):
        if ctrl.name == "textarea":
            val = ctrl.get_text().strip() or str(ctrl.get("value") or "").strip()
        else:
            val = str(ctrl.get("value") or "").strip()
        if val:
            selected.append(val)
    for sel in root.find_all("select"):
        picked = sel.find("option", selected=True)
        if picked is not None and str(picked.get("value") or "") not in ("", "0"):
            label = _text_of(picked)
            if label:
                selected.append(label)
    return selected


def _parse_grade_text(grade_text: str) -> tuple[float | None, float | None]:
    """Extract ``(mark, maxmark)`` from Moodle's ``.info .grade`` text."""
    if not grade_text:
        return None, None
    match = _GRADE_FRACTION_RE.search(grade_text)
    if match:
        return float(match.group(1)), float(match.group(2))
    out_of = _MARKED_OUT_OF_RE.search(grade_text)
    if out_of:
        return None, float(out_of.group(1))
    return None, None


def _to_float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN check
        return None
    return num


def _infer_qtype(root: Tag) -> str:
    raw_classes = root.get("class")
    if isinstance(raw_classes, list):
        for token in raw_classes:
            if token in SUPPORTED_QTYPES:
                return token
    return ""


def _parse_single_question_tag(
    root: Tag, meta: dict[str, Any] | None = None
) -> dict[str, Any]:
    meta = meta or {}
    working = BeautifulSoup(str(root), "html.parser")
    qnode = working.select_one(".que") or working
    for noise in qnode.select("script, .questionflag, input[type=hidden]"):
        noise.decompose()

    qtext = qnode.select_one(".qtext")
    options: list[dict[str, Any]] = []
    answer = qnode.select_one(".answer")
    is_choice = (
        answer is not None
        and answer.select_one("input[type=radio], input[type=checkbox]") is not None
        and answer.select_one("select, input[type=text]") is None
    )

    if is_choice and answer is not None:
        for row in answer.find_all(recursive=False):
            if not isinstance(row, Tag):
                continue
            inp = row.select_one("input[type=radio], input[type=checkbox]")
            if inp is None:
                continue
            label_el = (
                row.select_one("[data-region=answer-label]")
                or row.find("label")
                or row
            )
            body = BeautifulSoup(str(label_el), "html.parser")
            num_el = body.select_one(".answernumber")
            label = _text_of(num_el)
            if num_el is not None:
                num_el.decompose()
            container = body.find(True) if body.contents else body
            options.append(
                {
                    "label": label,
                    "html": _inner_html(container) if isinstance(container, Tag) else str(body).strip(),
                    "text": _readable_text(container if isinstance(container, Tag) else body),
                    "chosen": inp.has_attr("checked"),
                    "verdict": _verdict_of_option_class(_class_str(row)),
                }
            )

    formulation = qnode.select_one(".formulation")
    formulation_html: str | None = None
    formulation_text: str | None = None
    selected_answers: list[str]
    if not is_choice and formulation is not None:
        f_frag = BeautifulSoup(str(formulation), "html.parser")
        f_root = f_frag.select_one(".formulation") or f_frag
        f_qtext = f_root.select_one(".qtext")
        if f_qtext is not None:
            f_qtext.decompose()
        for hidden in f_root.select("h4.accesshide, .accesshide, .sr-only"):
            hidden.decompose()
        formulation_text = _readable_text(f_root) or None
        formulation_html = _inner_html(f_root) or None
        selected_answers = _extract_selected_non_choice(f_root)
    else:
        selected_answers = [o["text"] for o in options if o["chosen"]]

    qnode_cls = _class_str(qnode) if isinstance(qnode, Tag) else ""
    state_cls = str(meta.get("stateclass") or qnode_cls)
    verdict = _verdict_of_question(state_cls)
    status = str(meta.get("status") or meta.get("state") or _text_of(qnode.select_one(".info .state")))

    parsed_mark, parsed_maxmark = _parse_grade_text(_text_of(qnode.select_one(".info .grade")))
    mark = _to_float_or_none(meta.get("mark"))
    if mark is None:
        mark = parsed_mark
    maxmark = _to_float_or_none(meta.get("maxmark"))
    if maxmark is None:
        maxmark = parsed_maxmark

    number = meta.get("number")
    if number is None:
        qno_text = _text_of(qnode.select_one(".info .qno"))
        if qno_text.isdigit():
            number = int(qno_text)

    slot = meta.get("slot")
    qtype = str(meta.get("type") or _infer_qtype(qnode if isinstance(qnode, Tag) else working))

    right_answer = _text_of(qnode.select_one(".rightanswer")) or None
    specific_el = qnode.select_one(".specificfeedback")
    general_el = qnode.select_one(".generalfeedback")
    specific_feedback = _inner_html(specific_el) or None
    general_feedback = _inner_html(general_el) or None

    return {
        "slot": int(slot) if slot is not None else None,
        "number": int(number) if number is not None else None,
        "type": qtype,
        "status": status,
        "state": str(meta.get("state") or status),
        "verdict": verdict,
        "mark": mark,
        "maxmark": maxmark,
        "text_html": _inner_html(qtext),
        "text": _readable_text(qtext) if qtext is not None else "",
        "options": options,
        "selected_answers": selected_answers,
        "formulation_html": formulation_html,
        "formulation_text": formulation_text,
        "right_answer": right_answer,
        "specific_feedback": specific_feedback,
        "specific_feedback_text": _readable_text(specific_el) if specific_el is not None else None,
        "general_feedback": general_feedback,
        "general_feedback_text": _readable_text(general_el) if general_el is not None else None,
    }


def parse_review_question(question_raw: dict[str, Any]) -> dict[str, Any]:
    """Parse a single raw question dict from ``mod_quiz_get_attempt_review``."""
    html_text = str(question_raw.get("html") or "")
    soup = BeautifulSoup(html_text, "html.parser")
    root = soup.select_one(".que") or soup.body or soup
    return _parse_single_question_tag(root, meta=question_raw)


def parse_review_html(html_text: str) -> dict[str, Any]:
    """Parse review HTML (single question or full review page) using BeautifulSoup4.

    Returns a dictionary containing ``questions`` (list of parsed question dicts)
    and ``question_count`` for both single- and multi-question inputs.
    """
    soup = BeautifulSoup(html_text or "", "html.parser")
    que_nodes = soup.select(".que")
    if que_nodes:
        questions = [_parse_single_question_tag(node) for node in que_nodes]
    elif soup.body is not None and soup.body.get_text(strip=True):
        questions = [_parse_single_question_tag(soup.body)]
    elif soup.get_text(strip=True):
        questions = [_parse_single_question_tag(soup)]
    else:
        questions = []

    return {
        "questions": questions,
        "question_count": len(questions),
    }


# ---------------------------------------------------------------------------
# Pure question HTML cleanup helpers (adapted from questionHtml.ts)


def html_to_plain(html_text: str) -> str:
    """Convert stored essay HTML into plain text with blank-line paragraphs."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.select("p, div, li, h1, h2, h3, h4, h5, h6"):
        block.append("\n\n")
    text = soup.get_text()
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _drag_words_to_selects(
    soup: BeautifulSoup,
    root: Tag,
    *,
    blank_label: str = "Blank {n}",
    choose_label: str = "Choose...",
) -> bool:
    """Convert Moodle ``ddwtos`` drag-words gaps into accessible ``<select>`` elements."""
    inputs = root.select("input.placeinput")
    if not inputs:
        return False
    for inp in inputs:
        cls = _class_str(inp)
        place_m = _PLACE_RE.search(cls)
        group_m = _GROUP_RE.search(cls)
        if not place_m or not group_m:
            return False
        place = place_m.group(1)
        group = group_m.group(1)
        choices: dict[str, str] = {}
        for home in root.select(f".draggrouphomes{group} .draghome"):
            choice_m = _CHOICE_RE.search(_class_str(home))
            if not choice_m:
                continue
            n = choice_m.group(1)
            label_text = _collapse_ws(home.get_text())
            if n not in choices:
                choices[n] = label_text
        if not choices:
            return False

        inp_name = str(inp.get("name") or "")
        inp_id = str(inp.get("id") or f"{inp_name}_select")
        inp_val = str(inp.get("value") or "")

        select = soup.new_tag("select", attrs={"name": inp_name, "id": inp_id})
        empty_opt = soup.new_tag("option", value="")
        empty_opt.string = choose_label
        select.append(empty_opt)
        for n, text in choices.items():
            opt = soup.new_tag("option", value=n)
            opt.string = text
            if inp_val == n:
                opt["selected"] = ""
            select.append(opt)

        label = soup.new_tag("label", attrs={"class": "sr-only", "for": inp_id})
        label.string = blank_label.format(n=int(place))

        for drop in root.select(f".drop.place{place}"):
            drop.decompose()
        inp.replace_with(label, select)

    for homes in root.select("[class*=draggrouphomes]"):
        homes.decompose()
    return True


def clean_question_html(
    html_text: str,
    *,
    clear_choice_label: str = "Clear my choice",
    blank_label: str = "Blank {n}",
    choose_label: str = "Choose...",
) -> dict[str, Any]:
    """Strip Moodle scripts/flags/sesskeys from question HTML without DOM APIs."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    root = soup.select_one(".que") or soup.body or soup
    for noise in root.select("script, style, link, noscript"):
        noise.decompose()

    flag_input = root.select_one(".questionflag input[type=hidden][name$=':flagged']")
    flag_name = str(flag_input.get("name")) if flag_input and flag_input.get("name") else None

    info = root.select_one(".info")
    if info is not None:
        info.decompose()
    for h4 in root.select("h4.accesshide"):
        h4.decompose()
    for acc in root.select(".accesshide"):
        classes = [c for c in (acc.get("class") or []) if c != "accesshide"]
        if "sr-only" not in classes:
            classes.append("sr-only")
        acc["class"] = " ".join(classes)

    # Convert multichoice aria-labelledby answer containers into <label for="...">
    for inp in root.select("input[aria-labelledby]"):
        target_id = str(inp.get("aria-labelledby") or "")
        inp_id = str(inp.get("id") or "")
        if not target_id or not inp_id:
            continue
        target = soup.find(id=target_id)
        if not isinstance(target, Tag) or target.name == "label":
            continue
        label = soup.new_tag("label")
        for attr, val in target.attrs.items():
            label[attr] = val
        label["for"] = inp_id
        for child in list(target.contents):
            label.append(child.extract())
        target.replace_with(label)

    # Replace Moodle's JS-driven "clear my choice" link with a plain button.
    for wrap in root.select(".qtype_multichoice_clearchoice"):
        none_radio = wrap.select_one("input[type=radio]")
        if none_radio is None:
            wrap.decompose()
            continue
        wrap.attrs.pop("aria-hidden", None)
        classes = [c for c in (wrap.get("class") or []) if c != "sr-only"]
        wrap["class"] = " ".join(classes)
        for lbl in wrap.find_all("label"):
            lbl.decompose()
        none_radio["tabindex"] = "-1"
        btn = soup.new_tag(
            "button",
            attrs={
                "type": "button",
                "data-clear": str(none_radio.get("name") or ""),
                "class": "btn btn-ghost btn-xs",
            },
        )
        btn.string = clear_choice_label
        wrap.append(btn)

    unsupported = root.select_one(_UNSUPPORTED_SELECTOR) is not None
    root_classes: Sequence[str] = (
        (root.get("class") or []) if isinstance(root, Tag) else []
    )
    if "ddwtos" in root_classes and isinstance(root, Tag):
        if not _drag_words_to_selects(
            soup, root, blank_label=blank_label, choose_label=choose_label
        ):
            unsupported = True

    essays: dict[str, dict[str, str]] = {}
    for ta in root.find_all("textarea"):
        name = str(ta.get("name") or "")
        fmt_input = root.select_one(f'input[name="{name}format"]') if name else None
        if fmt_input is not None and str(fmt_input.get("value") or "") == "1":
            raw_html = str(ta.get("value") or "") or ta.decode_contents()
            plain = html_to_plain(raw_html)
            essays[name] = {"html": raw_html, "text": plain}
            ta.clear()
            ta.string = plain
        rows_raw = str(ta.get("rows") or "0")
        if not rows_raw.isdigit() or int(rows_raw) < 8:
            ta["rows"] = "8"

    for selector, extra_classes in _CONTROL_CLASSES:
        for el in root.select(selector):
            current = list(el.get("class") or [])
            for cls in extra_classes:
                if cls not in current:
                    current.append(cls)
            el["class"] = " ".join(current)

    return {
        "html": str(root),
        "flag_name": flag_name,
        "essays": essays,
        "unsupported": unsupported,
    }


# ---------------------------------------------------------------------------
# Pure attempt validation, grading, and navigation helpers (attempt.ts / api.ts)


def attempt_blockers(
    access: dict[str, Any],
    qtypes: Iterable[str],
    attempt_access: dict[str, Any] | None = None,
    has_unfinished: bool = False,
) -> list[dict[str, Any]]:
    """Return reasons a quiz cannot be run headlessly; empty means no blockers."""
    blockers: list[dict[str, Any]] = []
    active_rules = list(access.get("activerulenames") or [])
    if any(r in SEB_RULES for r in active_rules):
        blockers.append({"kind": "seb"})
    unhandled = [
        r.removeprefix("quizaccess_")
        for r in active_rules
        if r not in HANDLED_ACCESS_RULES and r not in SEB_RULES
    ]
    if unhandled:
        blockers.append({"kind": "rules", "rules": unhandled})
    unsupported_types = [q for q in qtypes if q not in SUPPORTED_QTYPES]
    if unsupported_types:
        blockers.append({"kind": "qtypes", "types": unsupported_types})
    prevent_reasons = list(access.get("preventaccessreasons") or [])
    if prevent_reasons:
        blockers.append({"kind": "prevented", "reasons": prevent_reasons})
    elif not access.get("canattempt", True):
        blockers.append({"kind": "prevented", "reasons": []})
    if not has_unfinished and attempt_access:
        no_new = list(attempt_access.get("preventnewattemptreasons") or [])
        if no_new:
            blockers.append({"kind": "noNew", "reasons": no_new})
    return blockers


def needs_password(access: dict[str, Any]) -> bool:
    """Return True if the quiz requires a password preflight check."""
    return "quizaccess_password" in (access.get("activerulenames") or [])


def page_count(
    layout: str | None, questions: Sequence[dict[str, Any]] = ()
) -> int:
    """Count pages in a quiz attempt layout string like ``'1,2,0,3,0'``."""
    from_layout = sum(
        1 for token in (layout or "").split(",") if token.strip() == "0"
    )
    from_questions = max((int(q.get("page", 0)) + 1 for q in questions), default=0)
    return max(from_layout, from_questions, 1)


def unanswered_questions(questions: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return questions considered unanswered on the attempt summary."""
    return [
        q
        for q in questions
        if q.get("type") != "description"
        and not q.get("hasautosavedstep")
        and q.get("stateclass") in ("notyetanswered", "invalidanswer")
    ]


def is_answered(question: dict[str, Any]) -> bool:
    """Return True if a question is answerable and currently has an answer."""
    return question.get("type") != "description" and not unanswered_questions([question])


def warning_level(seconds_left: float) -> int | None:
    """Return countdown warning threshold (5 min, 1 min, or None)."""
    if seconds_left <= 60:
        return 1
    if seconds_left <= 300:
        return 5
    return None


def format_clock(seconds: float) -> str:
    """Format remaining seconds as ``H:MM:SS`` or ``M:SS``."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def quiz_state(
    quiz: dict[str, Any],
    attempts: Sequence[dict[str, Any]],
    *,
    now: float | None = None,
) -> str:
    """Compute display state: ``graded``, ``submitted``, ``upcoming``, ``closed``, or ``todo``."""
    current = time.time() if now is None else now
    finished = [a for a in attempts if a.get("state") == "finished"]
    if any(a.get("sumgrades") is not None for a in finished):
        return "graded"
    if finished:
        return "submitted"
    timeopen = int(quiz.get("timeopen") or 0)
    timeclose = int(quiz.get("timeclose") or 0)
    if timeopen > current:
        return "upcoming"
    if timeclose and timeclose < current:
        return "closed"
    return "todo"


def scaled_grade(quiz: dict[str, Any], sumgrades: float | None) -> float | None:
    """Scale a raw attempt score to the quiz's configured maximum grade."""
    total = _to_float_or_none(quiz.get("sumgrades"))
    if sumgrades is None or not total:
        return None
    max_grade = _to_float_or_none(quiz.get("grade")) or 0.0
    return (float(sumgrades) / total) * max_grade


def grade_from_attempts(
    quiz: dict[str, Any], attempts: Sequence[dict[str, Any]]
) -> float | None:
    """Compute the quiz grade from finished attempts using ``grademethod``.

    ``mod_quiz_get_user_best_grade`` hides the grade while an attempt is open;
    finished attempts still carry their ``sumgrades``.
    """
    finished = sorted(
        (
            a
            for a in attempts
            if a.get("state") == "finished" and a.get("sumgrades") is not None
        ),
        key=lambda a: int(a.get("attempt") or 0),
    )
    scores = [
        s
        for a in finished
        if (s := scaled_grade(quiz, _to_float_or_none(a.get("sumgrades")))) is not None
    ]
    if not scores:
        return None
    method = quiz.get("grademethod")
    if method == 2:
        return sum(scores) / len(scores)
    if method == 3:
        return scores[0]
    if method == 4:
        return scores[-1]
    return max(scores)


def format_grade(value: float, quiz: dict[str, Any] | None = None) -> str:
    """Format a numeric grade honoring ``decimalpoints`` (default 2)."""
    places = int(quiz["decimalpoints"]) if quiz and quiz.get("decimalpoints") is not None else 2
    formatted = f"{value:.{places}f}"
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted or "0"


def _unwrap_safe(item: Any) -> Any:
    """Unwrap ``MoodleClient.call_many_safe`` envelope dicts."""
    if isinstance(item, dict) and "ok" in item:
        return item.get("data") if item.get("ok") else None
    return item


def get_course_quizzes(
    client: MoodleClient,
    course_id: int,
    *,
    include_reviews: bool = True,
) -> list[dict[str, Any]]:
    """Fetch all quizzes in a course with attempts, best grades, and optional reviews."""
    quizzes = get_quizzes_by_courses(client, [course_id]).get(int(course_id), [])
    if not quizzes:
        return []

    meta_calls: list[tuple[str, dict[str, Any]]] = []
    for q in quizzes:
        qid = int(q["id"])
        meta_calls.append(("mod_quiz_get_user_attempts", {"quizid": qid, "status": "all"}))
        meta_calls.append(("mod_quiz_get_user_best_grade", {"quizid": qid}))

    meta_results = client.call_many_safe(meta_calls)

    enriched: list[dict[str, Any]] = []
    review_targets: list[tuple[int, int, int]] = []  # (quiz_idx, attempt_idx, attempt_id)

    for idx, q in enumerate(quizzes):
        attempts_res = _unwrap_safe(meta_results[idx * 2])
        best_res = _unwrap_safe(meta_results[idx * 2 + 1])
        attempts = list(attempts_res.get("attempts") or []) if isinstance(attempts_res, dict) else []
        best_grade = best_res if isinstance(best_res, dict) else None

        entry = dict(q)
        entry["attempts_list"] = attempts
        entry["best_grade"] = best_grade
        entry["computed_grade"] = grade_from_attempts(q, attempts)
        entry["state"] = quiz_state(q, attempts)
        entry["reviews"] = {}
        enriched.append(entry)

        if include_reviews:
            for a_idx, attempt in enumerate(attempts):
                if attempt.get("state") == "finished" and attempt.get("id") is not None:
                    review_targets.append((idx, a_idx, int(attempt["id"])))

    if review_targets:
        review_calls = [
            ("mod_quiz_get_attempt_review", {"attemptid": aid, "page": -1})
            for _, _, aid in review_targets
        ]
        review_results = client.call_many_safe(review_calls)
        for (q_idx, _a_idx, aid), raw_res in zip(review_targets, review_results):
            res = _unwrap_safe(raw_res)
            if not isinstance(res, dict):
                continue
            parsed_questions = [
                parse_review_question(rq) for rq in (res.get("questions") or [])
            ]
            enriched[q_idx]["reviews"][aid] = {
                "grade": res.get("grade"),
                "attempt": res.get("attempt"),
                "questions": parsed_questions,
                "raw_questions": list(res.get("questions") or []),
            }

    return enriched
