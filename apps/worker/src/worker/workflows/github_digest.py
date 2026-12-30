"""GitHub-Digest: gemergte PRs seit einem Datum und PRs, die auf Review warten.

Der Workflow wird manuell in Studio mit ``repo`` („owner/name") und ``since``
(ISO-Datum) gestartet und läuft on-behalf-of der startenden Person: Der
GitHub-Connector liest mit deren Credentials, der Slack-Connector postet den
Digest in deren Selbst-Konversation (DM an sich selbst).
"""

import json
from datetime import date
from typing import Any

import pydantic
import mistralai.workflows as workflows
from mistralai.workflows import Depends
from mistralai.workflows.plugins.mistralai import (
    ChatCompletionRequest,
    UserMessage,
    chat_parse_to_model,
)
from mistralai.workflows.plugins.mistralai.connectors import (
    ConnectorClient,
    connector,
    uses_connectors,
)

github = connector("github_app")
slack = connector("slack")

SEARCH_PAGE_SIZE = 100
MAX_SEARCH_PAGES = 10
BODY_PREVIEW_CHARS = 1200
SUMMARY_MODEL = "mistral-medium-latest"
SUMMARY_MAX_CHARS = 150

SEARCH_FIELDS = [
    "number",
    "title",
    "body",
    "state",
    "draft",
    "html_url",
    "user",
    "created_at",
    "closed_at",
    "pull_request",
]


class GithubDigestInput(pydantic.BaseModel):
    """Eingabe des Workflows: Ziel-Repository und Stichtag."""

    repo: str
    since: str

    @pydantic.field_validator("repo")
    @classmethod
    def repo_must_be_owner_name(cls, value: str) -> str:
        parts = value.strip().split("/")
        if len(parts) != 2 or not all(parts):
            raise ValueError("repo muss die Form 'owner/name' haben")
        return value.strip()

    @pydantic.field_validator("since")
    @classmethod
    def since_must_be_iso_date(cls, value: str) -> str:
        date.fromisoformat(value.strip())
        return value.strip()


class PullRequestInfo(pydantic.BaseModel):
    number: int
    title: str
    body: str
    url: str
    author: str


class PrSummary(pydantic.BaseModel):
    number: int
    summary: str


class DigestSummaries(pydantic.BaseModel):
    summaries: list[PrSummary]


def split_repo(repo: str) -> tuple[str, str]:
    owner, name = repo.split("/")
    return owner, name


def merged_query(since: str) -> str:
    return f"is:pr is:merged merged:>={since}"


def awaiting_review_query() -> str:
    return "is:pr is:open -is:draft"


def parse_tool_json(result: Any) -> Any:
    """JSON-Nutzlast aus einem rohen MCP-Tool-Ergebnis herauslösen."""
    if isinstance(result, dict) and "content" in result:
        blocks = result.get("content") or []
        texts = [
            block.get("text", "")
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        if not texts:
            raise ValueError("Tool-Ergebnis enthielt keinen Text-Content")
        return json.loads(texts[0])
    return result


def extract_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return payload["items"]
    if isinstance(payload, list):
        return payload
    raise ValueError("Unerwartete Form des Suchergebnisses")


def to_pull_request(item: dict[str, Any]) -> PullRequestInfo:
    user = item.get("user") or {}
    author = user.get("login") if isinstance(user, dict) else user
    return PullRequestInfo(
        number=int(item["number"]),
        title=str(item.get("title") or ""),
        body=str(item.get("body") or ""),
        url=str(item.get("html_url") or ""),
        author=str(author or ""),
    )


def find_user_id(payload: Any) -> str:
    """Slack-User-ID (beginnt mit ``U``) in einer Profil-Antwort finden."""
    if isinstance(payload, dict):
        for key in ("user_id", "id"):
            value = payload.get(key)
            if isinstance(value, str) and value.startswith("U"):
                return value
        for value in payload.values():
            found = find_user_id(value)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = find_user_id(value)
            if found:
                return found
    return ""


def build_summary_request(prs: list[PullRequestInfo]) -> ChatCompletionRequest:
    sections = []
    for pr in prs:
        body = pr.body[:BODY_PREVIEW_CHARS]
        sections.append(f"PR #{pr.number} von {pr.author}: {pr.title}\n{body}")
    prompt = (
        "Fasse jeden der folgenden Pull Requests in GENAU EINEM kurzen deutschen Satz "
        f"zusammen (maximal {SUMMARY_MAX_CHARS} Zeichen, ohne Aufzählungszeichen). "
        "Nutze ausschliesslich die gegebenen Titel und Beschreibungen und erfinde "
        "keine Details. Gib zu jeder PR-Nummer genau einen Eintrag zurück.\n\n"
        + "\n\n---\n\n".join(sections)
    )
    return ChatCompletionRequest(
        model=SUMMARY_MODEL,
        messages=[UserMessage(content=prompt)],
        temperature=0.2,
    )


def format_pr_line(pr: PullRequestInfo, summaries: dict[int, str]) -> str:
    summary = summaries.get(pr.number) or pr.title
    if pr.url:
        return f"• <{pr.url}|#{pr.number}> {summary}"
    return f"• #{pr.number} {summary}"


def format_digest(
    repo: str,
    since: str,
    merged: list[PullRequestInfo],
    awaiting: list[PullRequestInfo],
    summaries: dict[int, str],
) -> str:
    lines = [
        f"*GitHub-Digest für {repo}*",
        f"Gemergt seit {since} · Review-Wartende: offene PRs ohne Draft-Status",
        "",
        f"*Gemergte PRs ({len(merged)}):*",
    ]
    if merged:
        lines.extend(format_pr_line(pr, summaries) for pr in merged)
    else:
        lines.append(f"Keine gemergten PRs seit {since}.")
    lines.append("")
    lines.append(f"*Wartet auf Review ({len(awaiting)}):*")
    if awaiting:
        lines.extend(format_pr_line(pr, summaries) for pr in awaiting)
    else:
        lines.append("Aktuell wartet kein PR auf Review.")
    return "\n".join(lines)


@workflows.activity(name="search-github-prs")
async def search_github_prs(
    query: str,
    owner: str,
    repo: str,
    github_client: ConnectorClient = Depends(github),
) -> list[PullRequestInfo]:
    """Alle Treffer einer PR-Suche einsammeln (paginiert, dedupliziert)."""
    by_number: dict[int, PullRequestInfo] = {}
    for page in range(1, MAX_SEARCH_PAGES + 1):
        result = await github_client.call_tool(
            tool_name="search_pull_requests",
            arguments={
                "query": query,
                "owner": owner,
                "repo": repo,
                "fields": SEARCH_FIELDS,
                "perPage": SEARCH_PAGE_SIZE,
                "page": page,
            },
        )
        items = extract_items(parse_tool_json(result))
        for item in items:
            pr = to_pull_request(item)
            by_number[pr.number] = pr
        if len(items) < SEARCH_PAGE_SIZE:
            break
    return list(by_number.values())


@workflows.activity(name="post-digest-to-slack-self", retry_policy_max_attempts=1)
async def post_digest_to_slack_self(
    message: str,
    slack_client: ConnectorClient = Depends(slack),
) -> None:
    """Digest in die Selbst-Konversation posten (DM an die startende Person).

    ``retry_policy_max_attempts=1``: Das Senden ist kein idempotenter Schreibzugriff,
    ein Retry nach verlorenem Response würde die Nachricht duplizieren.
    """
    profile_result = await slack_client.call_tool(
        tool_name="slack_read_user_profile", arguments={}
    )
    user_id = find_user_id(parse_tool_json(profile_result))
    if not user_id:
        raise ValueError("Slack-User-ID der startenden Person nicht gefunden")
    await slack_client.call_tool(
        tool_name="slack_send_message",
        arguments={"channel_id": user_id, "message": message},
    )


@workflows.workflow.define(name="github-digest", on_behalf_of=True)
@uses_connectors(github, slack)
class GithubDigestWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, input: GithubDigestInput) -> str:
        owner, name = split_repo(input.repo)
        merged = await search_github_prs(merged_query(input.since), owner, name)
        awaiting = await search_github_prs(awaiting_review_query(), owner, name)

        summaries: dict[int, str] = {}
        all_prs = merged + awaiting
        if all_prs:
            request = build_summary_request(all_prs)
            parsed = await chat_parse_to_model(DigestSummaries, request)
            summaries = {entry.number: entry.summary for entry in parsed.summaries}

        digest = format_digest(input.repo, input.since, merged, awaiting, summaries)
        await post_digest_to_slack_self(digest)
        return digest
