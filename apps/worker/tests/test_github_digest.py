"""Unit-Tests für die reinen Hilfsfunktionen des github-digest-Workflows.

Die Connector-Activities selbst brauchen die Plattform und werden nicht hier,
sondern in einem echten Testlauf nach dem Deployment geprüft.
"""

import json

import pydantic
import pytest
from worker.workflows.github_digest import (
    BODY_PREVIEW_CHARS,
    SLACK_MAX_CHARS,
    SUMMARY_MODEL,
    GithubDigestInput,
    PullRequestInfo,
    awaiting_review_query,
    build_summary_request,
    extract_items,
    find_user_id,
    format_digest,
    format_pr_line,
    is_search_cut_off,
    merged_query,
    parse_tool_json,
    split_message,
    split_repo,
    to_pull_request,
)


def make_pr(number: int, **overrides) -> PullRequestInfo:
    base = {
        "number": number,
        "title": f"PR {number}",
        "body": f"Body {number}",
        "url": f"https://github.com/o/r/pull/{number}",
        "author": "ada",
    }
    base.update(overrides)
    return PullRequestInfo(**base)


def test_split_repo() -> None:
    assert split_repo("octocat/hello-world") == ("octocat", "hello-world")


def test_input_accepts_owner_name_and_iso_date() -> None:
    data = GithubDigestInput(repo="octocat/hello-world", since="2026-01-31")
    assert data.repo == "octocat/hello-world"
    assert data.since == "2026-01-31"


@pytest.mark.parametrize("repo", ["hello-world", "a/b/c", "", "/", "owner/"])
def test_input_rejects_bad_repo(repo: str) -> None:
    with pytest.raises(pydantic.ValidationError):
        GithubDigestInput(repo=repo, since="2026-01-31")


@pytest.mark.parametrize("since", ["31.01.2026", "2026-13-01", "2026-02-30", ""])
def test_input_rejects_bad_date(since: str) -> None:
    with pytest.raises(pydantic.ValidationError):
        GithubDigestInput(repo="o/r", since=since)


def test_search_queries() -> None:
    assert merged_query("2026-01-31") == "is:pr is:merged merged:>=2026-01-31"
    assert awaiting_review_query() == "is:pr is:open -is:draft"


def test_parse_tool_json_extracts_text_content() -> None:
    payload = {"items": [{"number": 1}]}
    result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
    assert parse_tool_json(result) == payload


def test_parse_tool_json_passes_plain_payload_through() -> None:
    assert parse_tool_json([{"number": 1}]) == [{"number": 1}]


def test_parse_tool_json_rejects_missing_text() -> None:
    with pytest.raises(ValueError):
        parse_tool_json({"content": [{"type": "image"}]})


def test_parse_tool_json_shows_non_json_text() -> None:
    with pytest.raises(ValueError, match="API rate limit exceeded"):
        parse_tool_json(
            {"content": [{"type": "text", "text": "API rate limit exceeded"}]}
        )


def test_extract_items_from_wrapped_and_bare_results() -> None:
    assert extract_items({"items": [{"number": 1}]}) == [{"number": 1}]
    assert extract_items([{"number": 2}]) == [{"number": 2}]
    with pytest.raises(ValueError):
        extract_items({"total_count": 1})


def test_is_search_cut_off_only_beyond_the_github_limit() -> None:
    assert not is_search_cut_off({"total_count": 1000, "items": []})
    assert is_search_cut_off({"total_count": 1001, "items": []})
    assert is_search_cut_off([])


def test_to_pull_request_maps_fields() -> None:
    pr = to_pull_request(
        {
            "number": 42,
            "title": "Fix login",
            "body": None,
            "html_url": "https://github.com/o/r/pull/42",
            "user": {"login": "ada"},
        }
    )
    assert pr.number == 42
    assert pr.body == ""
    assert pr.author == "ada"


def test_find_user_id_prefers_user_id_key() -> None:
    assert find_user_id({"user_id": "U0B91KA8QVB", "id": "UOTHER"}) == "U0B91KA8QVB"


def test_find_user_id_accepts_enterprise_grid_id() -> None:
    assert find_user_id({"user_id": "W0B91KA8QVB"}) == "W0B91KA8QVB"


def test_find_user_id_searches_nested_payload() -> None:
    payload = {"profile": {"user": {"id": "U0B91KA8QVB"}}, "team_id": "T123"}
    assert find_user_id(payload) == "U0B91KA8QVB"


def test_find_user_id_ignores_ids_of_other_people() -> None:
    assert find_user_id({"name": "ada", "manager": {"id": "U0BOSS"}}) == ""
    assert find_user_id({"profile": {"manager": {"id": "U0BOSS"}}}) == ""


def test_find_user_id_returns_empty_when_missing() -> None:
    assert find_user_id({"team_id": "T123", "channel": "C123"}) == ""


def test_format_pr_line_links_and_summarizes() -> None:
    pr = make_pr(42)
    line = format_pr_line(pr, {42: "Login-Fehler behoben."})
    assert line == "• <https://github.com/o/r/pull/42|#42> Login-Fehler behoben."


def test_format_pr_line_falls_back_to_title_and_plain_number() -> None:
    pr = make_pr(7, url="")
    assert format_pr_line(pr, {}) == "• #7 PR 7"


def test_format_digest_with_entries() -> None:
    digest = format_digest(
        "o/r",
        "2026-01-01",
        [make_pr(1)],
        [make_pr(2)],
        {1: "Erste Zusammenfassung.", 2: "Zweite Zusammenfassung."},
    )
    assert "*GitHub-Digest für o/r*" in digest
    assert "*Gemergte PRs (1):*" in digest
    assert "• <https://github.com/o/r/pull/1|#1> Erste Zusammenfassung." in digest
    assert "*Wartet auf Review (1):*" in digest
    assert "• <https://github.com/o/r/pull/2|#2> Zweite Zusammenfassung." in digest


def test_format_digest_with_empty_sections() -> None:
    digest = format_digest("o/r", "2026-01-01", [], [], {})
    assert "Keine gemergten PRs seit 2026-01-01." in digest
    assert "Aktuell wartet kein PR auf Review." in digest


def test_split_message_keeps_every_line_within_slack_limit() -> None:
    digest = format_digest(
        "o/r", "2026-01-01", [make_pr(n) for n in range(400)], [make_pr(400)], {}
    )
    parts = split_message(digest)
    assert len(parts) > 1
    assert all(len(part) <= SLACK_MAX_CHARS for part in parts)
    lines = [line for part in parts for line in part.split("\n") if line]
    assert lines == [line for line in digest.split("\n") if line]


def test_split_message_cuts_overlong_line() -> None:
    line = "x" * (SLACK_MAX_CHARS + 1)
    assert split_message(f"a\n{line}\nb") == ["a", "x" * SLACK_MAX_CHARS, "x\nb"]


def test_split_message_keeps_short_message_whole() -> None:
    assert split_message("a\n\nb") == ["a\n\nb"]


def test_build_summary_request_contains_all_prs_and_truncates_bodies() -> None:
    long_body = "x" * (BODY_PREVIEW_CHARS + 500)
    request = build_summary_request([make_pr(1), make_pr(2, body=long_body)])
    assert request.model == SUMMARY_MODEL
    content = request.messages[0].content
    assert "#1" in content and "#2" in content
    assert content.endswith("\n" + "x" * BODY_PREVIEW_CHARS)
