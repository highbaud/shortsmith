from shortsmith._process import json_events


def test_json_events_keeps_only_json_object_lines():
    stdout = "\n".join([
        '{"event": "ok", "in": "a.wav"}',
        "",
        "   ",
        "loading model...",
        "[1, 2]",
        '"text"',
        "42",
        '  {"event": "fail"}  ',
        "{not json}",
        '{"event": "ok"} trailing',
        "{}",
    ])
    assert list(json_events(stdout)) == [
        {"event": "ok", "in": "a.wav"},
        {"event": "fail"},
        {},
    ]


def test_json_events_empty_output():
    assert list(json_events("")) == []
