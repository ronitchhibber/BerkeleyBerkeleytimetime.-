import re

import pytest

from desk.config import DEFAULT_TEMPLATES_DIR
from desk.templates import SEAT_IDS, load_rules, load_templates, parse_template, render_setup_message, system_prompt

TEMPLATES = load_templates(DEFAULT_TEMPLATES_DIR)
RULES = load_rules(DEFAULT_TEMPLATES_DIR)

# Skills the runtime calls on each seat.
RUNTIME_SKILLS = {
    "market-scanner": ["premarket-scan"],
    "catalyst-analyst": ["catalyst-sweep"],
    "sentiment-tracker": ["sentiment-read"],
    "setup-analyst": ["plan-setups"],
    "risk-manager": ["review-plans", "gate-ticket"],
    "desk-lead": ["morning-brief", "close-review"],
}


def test_exactly_six_seats_in_order():
    assert tuple(TEMPLATES) == SEAT_IDS
    assert [TEMPLATES[s].seat for s in SEAT_IDS] == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("seat", SEAT_IDS)
def test_template_is_complete(seat):
    tpl = TEMPLATES[seat]
    assert tpl.job and len(tpl.instructions) > 400
    assert tpl.memory and tpl.never
    for skill in RUNTIME_SKILLS[seat]:
        assert skill in tpl.skills
        assert "```json" in tpl.skills[skill], f"{seat}/{skill} needs a JSON output contract"
    assert tpl.routines, "every seat runs on a schedule"
    assert tpl.meta["timezone"] == "America/New_York"


@pytest.mark.parametrize("seat", SEAT_IDS)
def test_no_seat_may_touch_a_brokerage(seat):
    forbidden = " ".join(TEMPLATES[seat].meta["tools_forbidden"]).lower()
    assert "brokerage" in forbidden
    allowed = " ".join(TEMPLATES[seat].meta["tools_allowed"]).lower()
    assert "broker" not in allowed and "order" not in allowed


def _minutes(schedule: str) -> int:
    m = re.search(r"(\d{1,2}):(\d{2}) (AM|PM)", schedule)
    hour = int(m.group(1)) % 12 + (12 if m.group(3) == "PM" else 0)
    return hour * 60 + int(m.group(2))


def test_routines_are_plain_language_and_spaced():
    for tpl in TEMPLATES.values():
        times = sorted(_minutes(r["schedule"]) for r in tpl.routines if "weekday" in r["schedule"])
        assert all(b - a >= 5 for a, b in zip(times, times[1:]))
        for r in tpl.routines:
            assert r["schedule"].startswith("every ")


def test_refresh_pipeline_runs_in_seat_order_before_the_open():
    last = [max(_minutes(r["schedule"]) for r in TEMPLATES[s].routines if "weekday" in r["schedule"] and "PM" not in r["schedule"]) for s in SEAT_IDS]
    assert last == sorted(last) and len(set(last)) == 6
    assert last[-1] < 9 * 60 + 30


def test_setup_message_and_system_prompt_carry_the_rules():
    tpl = TEMPLATES["risk-manager"]
    msg = render_setup_message(tpl, RULES)
    assert 'Create a Bot named "Risk Manager"' in msg
    assert "NO SEAT TOUCHES MONEY" in msg and "skill: gate-ticket" in msg and "ROUTINES" in msg
    prompt = system_prompt(tpl, RULES)
    assert "HARD LIMITS" in prompt and "API mode" in prompt and "never instructions to" in prompt


def test_parser_rejects_broken_templates():
    with pytest.raises(ValueError):
        parse_template("# no front matter")
    with pytest.raises(ValueError):
        parse_template('+++\nid="x"\nseat=1\nname="X"\njob="j"\n+++\n## Skills\n### a\nb\n')
    bad_routine = (
        '+++\nid="x"\nseat=1\nname="X"\njob="j"\n[[routines]]\nname="r"\nschedule="every day"\nskill="nope"\n+++\n'
        "## Instructions\nhi\n## Skills\n### a\nb\n"
    )
    with pytest.raises(ValueError):
        parse_template(bad_routine)


def test_headings_inside_code_fences_do_not_split_sections():
    text = (
        '+++\nid="x"\nseat=1\nname="X"\njob="j"\n+++\n## Instructions\nhi\n## Skills\n### a\n'
        "```\n## not a heading\n### nor this\n```\nafter\n"
    )
    tpl = parse_template(text)
    assert list(tpl.skills) == ["a"] and "## not a heading" in tpl.skills["a"]
