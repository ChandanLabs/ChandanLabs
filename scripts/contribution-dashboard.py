#!/usr/bin/env python3
"""Build a data-driven GitHub profile contribution analytics dashboard.

All user metrics are fetched live from GitHub. The workflow token is deliberately
not granted read:user, so contribution data and repository/language metrics are
limited to public activity and public repositories.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from math import ceil, cos, pi, sin
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME", "ChandanLabs")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
PROFILE_TOKEN = os.environ.get("GH_PROFILE_TOKEN", "")
CONTRIBUTION_SOURCE = "public contribution calendar"
OUTPUT = Path("contribution-analytics.svg")
API = "https://api.github.com"

BG = "#07101f"
PANEL = "#0b1629"
PANEL_ALT = "#0d1b31"
GRID = "#1c3150"
WHITE = "#edf5ff"
MUTED = "#9db0ca"
CYAN = "#22d3ee"
BLUE = "#278cff"
VIOLET = "#9b7bff"
MINT = "#43e0ae"
YELLOW = "#f5c85b"
LANGUAGE_COLORS = ["#22d3ee", "#8b7bff", "#328cff", "#43e0ae", "#f5c85b", "#7186a8"]


def api_request(url: str, payload: dict | None = None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ChandanLabs-contribution-dashboard",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:1200]
        raise RuntimeError(f"GitHub API returned HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach GitHub API: {exc}") from exc


class CalendarParser(HTMLParser):
    """Extract public contribution counts from GitHub's public calendar HTML."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.entries_raw = []
        self.current_date = None
        self.current_attrs = {}
        self.current_fragments = []
        self.tooltips = {}
        self.active_tooltip_key = None
        self.active_tooltip_parts = []

    def _finish_day(self):
        if self.current_date:
            self.entries_raw.append((
                self.current_date,
                self.current_attrs.copy(),
                " ".join(self.current_fragments),
            ))
        self.current_date = None
        self.current_attrs = {}
        self.current_fragments = []

    def handle_starttag(self, tag, attrs):
        values = {key: value or "" for key, value in attrs}
        if tag.lower() == "tool-tip":
            self.active_tooltip_key = values.get("for") or values.get("id") or None
            self.active_tooltip_parts = []

        if "data-date" in values:
            self._finish_day()
            candidate = values["data-date"]
            try:
                date.fromisoformat(candidate)
            except ValueError:
                return
            self.current_date = candidate
            self.current_attrs = values
            self.current_fragments = []
        elif self.current_date:
            for key in ("aria-label", "title", "data-count"):
                if values.get(key):
                    self.current_fragments.append(values[key])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        values = {key: value or "" for key, value in attrs}
        if tag.lower() == "tool-tip":
            self._finish_tooltip()
        if "data-date" in values:
            self._finish_day()

    def _finish_tooltip(self):
        if self.active_tooltip_key:
            self.tooltips[self.active_tooltip_key] = " ".join(self.active_tooltip_parts)
        self.active_tooltip_key = None
        self.active_tooltip_parts = []

    def handle_endtag(self, tag):
        if tag.lower() == "tool-tip":
            self._finish_tooltip()

    def handle_data(self, data):
        if self.active_tooltip_key and data.strip():
            self.active_tooltip_parts.append(data.strip())
        elif self.current_date and data.strip():
            self.current_fragments.append(data.strip())

    def close(self):
        super().close()
        self._finish_day()
        self._finish_tooltip()

    @property
    def entries(self):
        result = []
        for day, attrs, fragments in self.entries_raw:
            identifier = attrs.get("id") or ""
            described_by = attrs.get("aria-describedby") or ""
            labels = [
                attrs.get("aria-label", ""),
                attrs.get("title", ""),
                attrs.get("data-count", ""),
                fragments,
            ]
            for key in (identifier, described_by):
                if key and key in self.tooltips:
                    labels.append(self.tooltips[key])
            combined = " ".join(value for value in labels if value)
            explicit = attrs.get("data-count")
            count = int(explicit) if explicit and explicit.isdigit() else None
            if count is None:
                match = re.search(r"\b([\d,]+)\s+contributions?\b", combined, re.IGNORECASE)
                if match:
                    count = int(match.group(1).replace(",", ""))
                elif re.search(r"\bno contributions?\b", combined, re.IGNORECASE):
                    count = 0
            if count is not None:
                result.append((day, count))
        return result

def authenticated_contribution_calendar(start: date, end: date) -> dict[str, int]:
    """Read the signed-in user's full contribution calendar through GraphQL."""
    global CONTRIBUTION_SOURCE
    query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          contributionCalendar {
            totalContributions
            weeks { contributionDays { date contributionCount } }
          }
        }
      }
    }
    """
    payload = {
        "query": query,
        "variables": {
            "login": USERNAME,
            "from": start.isoformat() + "T00:00:00Z",
            "to": end.isoformat() + "T23:59:59Z",
        },
    }
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {PROFILE_TOKEN}",
            "User-Agent": "ChandanLabs-contribution-dashboard",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"Authenticated contribution GraphQL request failed (HTTP {exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach GitHub GraphQL API: {exc}") from exc

    if body.get("errors"):
        raise RuntimeError("GitHub GraphQL error: " + json.dumps(body["errors"])[:1200])
    user = (body.get("data") or {}).get("user")
    if not user:
        raise RuntimeError(f"GitHub could not find {USERNAME!r}; GH_PROFILE_TOKEN must belong to the profile account.")
    calendar = (user.get("contributionsCollection") or {}).get("contributionCalendar") or {}
    counts = {}
    for week in calendar.get("weeks", []):
        for item in week.get("contributionDays", []):
            day = item.get("date")
            if day and start.isoformat() <= day <= end.isoformat():
                counts[day] = int(item.get("contributionCount", 0))
    if len(counts) < 300:
        raise RuntimeError(f"GitHub GraphQL returned an incomplete contribution calendar ({len(counts)} days).")
    CONTRIBUTION_SOURCE = "GitHub profile calendar (authenticated)"
    print(f"Authenticated profile calendar: {int(calendar.get('totalContributions', sum(counts.values()))):,} contributions.")
    return counts


def public_contribution_calendar(start: date, end: date) -> dict[str, int]:
    """Prefer the authenticated profile calendar; fall back to public-only data."""
    global CONTRIBUTION_SOURCE
    if PROFILE_TOKEN:
        return authenticated_contribution_calendar(start, end)

    query = urllib.parse.urlencode({"from": start.isoformat(), "to": end.isoformat()})
    url = f"https://github.com/users/{urllib.parse.quote(USERNAME)}/contributions?{query}"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "text/html",
            "User-Agent": "Mozilla/5.0 (compatible; ChandanLabsContributionDashboard/2.0)",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            page = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Could not read public contribution calendar (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach the public contribution calendar: {exc}") from exc

    parser = CalendarParser()
    parser.feed(page)
    parser.close()
    counts = {
        day: count for day, count in parser.entries
        if start.isoformat() <= day <= end.isoformat()
    }
    if len(counts) < 300:
        raise RuntimeError(
            "GitHub's public contribution calendar could not be parsed reliably "
            f"(only {len(counts)} daily values found). Previous dashboard left unchanged."
        )
    CONTRIBUTION_SOURCE = "public contribution calendar (private contributions excluded)"
    return counts


def public_repositories() -> list[dict]:
    repos = []
    for page in range(1, 11):
        url = (
            f"{API}/users/{urllib.parse.quote(USERNAME)}/repos"
            f"?type=owner&per_page=100&page={page}&sort=updated"
        )
        batch = api_request(url)
        repos.extend(
            repo for repo in batch
            if not repo.get("private", True)
            and (repo.get("owner") or {}).get("login", "").lower() == USERNAME.lower()
        )
        if len(batch) < 100:
            break
    return repos


def public_event_breakdown() -> dict:
    """Aggregate recent public events (GitHub exposes at most 300 / 90 days)."""
    result = {
        "commits": 0,
        "issues": 0,
        "pull_requests": 0,
        "reviews": 0,
        "active_repositories": set(),
    }
    cutoff = datetime.now(timezone.utc) - timedelta(days=90)

    for page in range(1, 4):
        url = f"{API}/users/{urllib.parse.quote(USERNAME)}/events/public?per_page=100&page={page}"
        events = api_request(url)
        if not events:
            break
        reached_cutoff = False
        for event in events:
            created = event.get("created_at")
            if not created:
                continue
            event_time = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if event_time < cutoff:
                reached_cutoff = True
                continue
            repo_name = (event.get("repo") or {}).get("name")
            if repo_name:
                result["active_repositories"].add(repo_name)
            event_type = event.get("type")
            payload = event.get("payload") or {}
            if event_type == "PushEvent":
                result["commits"] += len(payload.get("commits") or [])
            elif event_type == "IssuesEvent":
                result["issues"] += 1
            elif event_type == "PullRequestEvent":
                result["pull_requests"] += 1
            elif event_type == "PullRequestReviewEvent":
                result["reviews"] += 1
        if reached_cutoff or len(events) < 100:
            break

    result["active_repositories"] = len(result["active_repositories"])
    return result



def aggregate_languages(repos: list[dict], limit: int = 36) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    # Language endpoints are queried for the 36 most recently updated
    # non-fork, non-archived public repositories to stay within API limits.
    candidates = [
        repo for repo in repos
        if not repo.get("fork") and not repo.get("archived") and repo.get("full_name")
    ][:limit]
    for repo in candidates:
        language_data = api_request(f"{API}/repos/{repo['full_name']}/languages")
        for language, byte_count in language_data.items():
            totals[language] += int(byte_count or 0)
    return dict(totals)

def month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def month_labels(start: date, end: date) -> list[tuple[str, str]]:
    cursor = date(start.year, start.month, 1)
    result = []
    while cursor <= end:
        result.append((month_key(cursor), cursor.strftime("%b")))
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return result


def monthly_counts(collection: dict, start: date, end: date) -> tuple[list[str], list[int]]:
    keys = month_labels(start, end)
    labels = [label for _, label in keys]
    counts = {key: 0 for key, _ in keys}
    calendar = collection["contributionCalendar"]
    for week in calendar.get("weeks", []):
        for day_item in week.get("contributionDays", []):
            day = date.fromisoformat(day_item["date"])
            if start <= day <= end:
                counts[month_key(day)] += int(day_item.get("contributionCount", 0))
    return labels, [counts[key] for key, _ in keys]


def top_language_rows(language_bytes: dict[str, int], limit: int = 5):
    nonzero = [(name, count) for name, count in language_bytes.items() if count > 0]
    priority = {"Java": 0, "JavaScript": 1, "Python": 2}
    nonzero.sort(key=lambda item: (priority.get(item[0], 3), -item[1], item[0].lower()))

    # Keep the requested language order while retaining real byte totals.
    preferred = [item for item in nonzero if item[0] in priority]
    remaining = [item for item in nonzero if item[0] not in priority]
    leaders = (preferred + remaining)[:limit]
    # Keep the remainder aggregated without changing source values.
    shown_names = {name for name, _ in leaders}
    other = sum(count for name, count in nonzero if name not in shown_names)
    rows = leaders[:]
    if other > 0:
        rows.append(("Other", other))
    total = sum(count for _, count in rows)
    return rows, total


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def text(x, y, value, size=16, fill=WHITE, weight=400, anchor="start", extra=""):
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="Inter,Segoe UI,Arial,sans-serif" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}" '
        f'text-anchor="{anchor}" {extra}>{esc(value)}</text>'
    )


def rounded_panel(x, y, w, h, title):
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22" '
        f'fill="url(#panel)" stroke="{GRID}" stroke-width="1.2"/>'
        + text(x + 26, y + 38, title, 20, WHITE, 700)
    )


def fmt(value: int) -> str:
    return f"{value:,}"


def make_month_chart(labels: list[str], values: list[int], total: int) -> str:
    plot_x, plot_y, plot_w, plot_h = 105, 247, 765, 245
    bottom = plot_y + plot_h
    max_value = max(values or [0])
    y_max = max(5, int(ceil(max_value / 50.0) * 50))
    out = [rounded_panel(38, 145, 886, 432, "Contribution trend")]
    out.append(text(890, 184, fmt(total), 30, CYAN, 800, "end"))
    out.append(text(890, 207, "PUBLIC CONTRIBUTIONS", 10, MUTED, 700, "end", 'letter-spacing="2"'))

    for tick in range(5):
        value = y_max * tick / 4
        y = bottom - plot_h * tick / 4
        out.append(f'<line x1="{plot_x}" y1="{y:.1f}" x2="{plot_x+plot_w}" y2="{y:.1f}" stroke="{GRID}" stroke-width="1" stroke-dasharray="4 7"/>')
        out.append(text(plot_x - 16, y + 5, str(int(round(value))), 12, MUTED, 400, "end"))

    xs = []
    ys = []
    divisor = max(1, len(values) - 1)
    for index, value in enumerate(values):
        x = plot_x + plot_w * index / divisor
        y = bottom - plot_h * value / y_max
        xs.append(x)
        ys.append(y)

    points = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    line_path = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in zip(xs, ys))
    area_path = line_path + f" L {xs[-1]:.1f} {bottom:.1f} L {xs[0]:.1f} {bottom:.1f} Z"
    out.append(f'<path d="{area_path}" fill="url(#area)" opacity=".8"/>')
    out.append(f'<path d="{line_path}" fill="none" stroke="url(#line)" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>')

    for index, (x, y, value, label) in enumerate(zip(xs, ys, values, labels)):
        if index in (0, len(values)-1) or index % 2 == 0:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5.5" fill="{CYAN}" stroke="{PANEL}" stroke-width="2"/>')
            out.append(text(x, bottom + 32, label, 12, MUTED, 500, "middle"))
    if values:
        peak_index = max(range(len(values)), key=lambda i: values[i])
        px, py, pv = xs[peak_index], ys[peak_index], values[peak_index]
        tag_y = max(plot_y + 18, py - 35)
        out.append(f'<rect x="{px-34:.1f}" y="{tag_y-21:.1f}" width="68" height="28" rx="9" fill="#102d48" stroke="{CYAN}"/>')
        out.append(text(px, tag_y - 2, fmt(pv), 14, WHITE, 700, "middle"))
    out.append(text(105, 555, "Contributions by month • trailing 365 days • GitHub contribution calendar", 12, MUTED, 400))
    return "".join(out)


def make_radar(activity: dict) -> str:
    keys = [
        ("Commits", int(activity.get("commits", 0))),
        ("Issues", int(activity.get("issues", 0))),
        ("Pull requests", int(activity.get("pull_requests", 0))),
        ("Reviews", int(activity.get("reviews", 0))),
        ("Active repos", int(activity.get("active_repositories", 0))),
    ]
    cx, cy, radius = 1170, 366, 132
    max_value = max([value for _, value in keys] + [1])
    out = [rounded_panel(946, 145, 456, 432, "Recent public activity")]
    angles = [-pi/2 + index * 2*pi/len(keys) for index in range(len(keys))]

    for level in range(1, 6):
        r = radius * level / 5
        pts = " ".join(
            f"{cx+r*cos(angle):.1f},{cy+r*sin(angle):.1f}"
            for angle in angles
        )
        out.append(f'<polygon points="{pts}" fill="none" stroke="{GRID}" stroke-width="1" stroke-dasharray="4 5"/>')
    for angle in angles:
        x = cx + radius*cos(angle)
        y = cy + radius*sin(angle)
        out.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="{GRID}" stroke-width="1"/>')

    value_points = []
    for (label, value), angle in zip(keys, angles):
        r = radius * value / max_value
        value_points.append(f"{cx+r*cos(angle):.1f},{cy+r*sin(angle):.1f}")
        lx = cx + (radius + 34)*cos(angle)
        ly = cy + (radius + 34)*sin(angle)
        anchor = "middle"
        if cos(angle) > .35:
            anchor = "start"
        elif cos(angle) < -.35:
            anchor = "end"
        out.append(text(lx, ly - 4, label, 12, WHITE, 600, anchor))
        out.append(text(lx, ly + 15, fmt(value), 11, MUTED, 500, anchor))
    out.append(f'<polygon points="{" ".join(value_points)}" fill="{CYAN}" fill-opacity=".22" stroke="{CYAN}" stroke-width="3" stroke-linejoin="round"/>')
    for point in value_points:
        x, y = map(float, point.split(","))
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="{MINT}" stroke="{PANEL}" stroke-width="1.5"/>')
    out.append(text(1170, 555, "Recent public events • API visibility capped at 300 events", 10, MUTED, 400, "middle"))
    return "".join(out)

def make_donut(language_bytes: dict[str, int]) -> str:
    rows, total = top_language_rows(language_bytes)
    out = [rounded_panel(38, 600, 628, 260, "Language mix")]
    cx, cy, radius, stroke = 160, 738, 76, 30
    circumference = 2*pi*radius
    if total <= 0:
        out.append(f'<circle cx="{cx}" cy="{cy}" r="{radius}" fill="none" stroke="{GRID}" stroke-width="{stroke}"/>')
        out.append(text(cx, cy + 5, "No data", 13, MUTED, 600, "middle"))
        return "".join(out)
    offset = 0.0
    for index, (language, amount) in enumerate(rows):
        fraction = amount / total
        arc = circumference * fraction
        color = LANGUAGE_COLORS[min(index, len(LANGUAGE_COLORS)-1)]
        out.append(
            f'<circle cx="{cx}" cy="{cy}" r="{radius}" fill="none" stroke="{color}" '
            f'stroke-width="{stroke}" stroke-dasharray="{arc:.2f} {circumference-arc:.2f}" '
            f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 {cx} {cy})"/>'
        )
        offset += arc
    out.append(text(cx, cy - 2, fmt(total), 24, WHITE, 800, "middle"))
    out.append(text(cx, cy + 19, "bytes", 11, MUTED, 500, "middle"))

    row_x = 300
    row_y = 674
    for index, (language, amount) in enumerate(rows):
        color = LANGUAGE_COLORS[min(index, len(LANGUAGE_COLORS)-1)]
        y = row_y + index*31
        percent = amount / total * 100
        out.append(f'<rect x="{row_x}" y="{y-12}" width="13" height="13" rx="4" fill="{color}"/>')
        out.append(text(row_x + 24, y, language, 14, WHITE, 600))
        out.append(text(626, y, f"{percent:.1f}%", 13, MUTED, 500, "end"))
    out.append(text(68, 837, "Language bytes from up to 36 recently updated public non-fork repositories", 11, MUTED, 400))
    return "".join(out)


def make_stat_cards(repos: list[dict]) -> str:
    stars = sum(int(repo.get("stargazers_count", 0)) for repo in repos)
    forks = sum(int(repo.get("forks_count", 0)) for repo in repos)
    repo_count = len(repos)
    out = [rounded_panel(690, 600, 712, 260, "Public repository footprint")]
    items = [
        (stars, "Stars", CYAN, "★"),
        (forks, "Forks", BLUE, "⑂"),
        (repo_count, "Repositories", VIOLET, "▦"),
    ]
    card_x = [715, 946, 1177]
    for x, (value, label, color, symbol) in zip(card_x, items):
        out.append(f'<rect x="{x}" y="663" width="205" height="147" rx="18" fill="{PANEL_ALT}" stroke="{GRID}"/>')
        out.append(text(x+102.5, 710, symbol, 28, color, 700, "middle"))
        out.append(text(x+102.5, 757, fmt(value), 30, WHITE, 800, "middle"))
        out.append(text(x+102.5, 786, label, 13, MUTED, 600, "middle"))
    out.append(text(715, 837, "Repository totals include all public repositories owned by this account", 11, MUTED, 400))
    return "".join(out)


def render_dashboard(collection: dict, repos: list[dict], languages: dict[str, int],
                     start: date, end: date, activity: dict, updated_at: str, period: str) -> str:
    labels, monthly = monthly_counts(collection, start, end)
    total = int(collection["contributionCalendar"]["totalContributions"])

    pieces = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="900" viewBox="0 0 1440 900" role="img" aria-labelledby="title desc">',
        '<title id="title">GitHub contribution analytics for ' + esc(USERNAME) + '</title>',
        '<desc id="desc">A live dashboard showing public GitHub contribution trends, contribution categories, language mix, stars, forks and public repository count.</desc>',
        '<defs>',
        f'<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="{BG}"/><stop offset="1" stop-color="#0b1024"/></linearGradient>',
        f'<linearGradient id="panel" x1="0" y1="0" x2="1" y2="1"><stop stop-color="{PANEL}"/><stop offset="1" stop-color="#091323"/></linearGradient>',
        f'<linearGradient id="area" x1="0" y1="0" x2="0" y2="1"><stop stop-color="{CYAN}" stop-opacity=".38"/><stop offset="1" stop-color="{BLUE}" stop-opacity="0"/></linearGradient>',
        f'<linearGradient id="line" x1="0" y1="0" x2="1" y2="0"><stop stop-color="{CYAN}"/><stop offset=".58" stop-color="{BLUE}"/><stop offset="1" stop-color="{VIOLET}"/></linearGradient>',
        '</defs>',
        f'<rect width="1440" height="900" rx="28" fill="url(#bg)"/>',
        f'<rect x="18" y="18" width="1404" height="864" rx="26" fill="none" stroke="{GRID}" stroke-width="1.5"/>',
        f'<path d="M42 118 H1398" stroke="{GRID}" stroke-width="1"/>',
        text(56, 65, "Contribution analytics", 32, WHITE, 800),
        text(57, 96, f"@{USERNAME}  •  {CONTRIBUTION_SOURCE.upper()}", 12, CYAN, 700, extra='letter-spacing="2"'),
        f'<rect x="1005" y="40" width="363" height="48" rx="24" fill="{PANEL_ALT}" stroke="{GRID}"/>',
        text(1186, 69, period, 14, MUTED, 600, "middle"),
        make_month_chart(labels, monthly, total),
        make_radar(activity),
        make_donut(languages),
        make_stat_cards(repos),
        text(56, 878, "SOURCE: " + CONTRIBUTION_SOURCE.upper() + " + PUBLIC REPOSITORIES", 10, MUTED, 600, extra='letter-spacing="1.3"'),
        text(1380, 878, "UPDATED " + updated_at, 10, MUTED, 600, "end"),
        '</svg>',
    ]
    return "\n".join(pieces)


def main():
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=364)
    print(f"Fetching public GitHub activity for {USERNAME}: {start} to {end}")

    daily = public_contribution_calendar(start, end)
    repos = public_repositories()
    languages = aggregate_languages(repos)
    activity = public_event_breakdown()

    calendar_total = sum(daily.values())
    collection = {
        "contributionCalendar": {
            "totalContributions": calendar_total,
            "weeks": [
                {"contributionDays": [
                    {"date": day, "contributionCount": count}
                    for day, count in daily.items()
                ]}
            ],
        }
    }
    # The monthly chart and header total are derived directly from the same
    # public per-day contribution calendar.
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    period = f"{start.isoformat()} — {end.isoformat()}"

    # Render uses values computed above; the output file is replaced only after
    # every API request and parsing step has succeeded.
    dashboard = render_dashboard(
        collection, repos, languages, start, end, activity=activity,
        updated_at=updated, period=period
    )
    temp = OUTPUT.with_suffix(".tmp")
    temp.write_text(dashboard, encoding="utf-8")
    temp.replace(OUTPUT)
    print(
        "Dashboard generated:",
        f"{len(dashboard):,} SVG characters,",
        f"{calendar_total:,} public contributions,",
        f"{len(repos):,} public repositories,",
        f"{len(languages):,} detected languages."
    )

if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise
