"""CLI tool to check OpenCode Go subscription usage."""

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

import httpx


GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
RESET = "\033[0m"


def color_for(percent: int) -> str:
    if percent > 80:
        return RED
    if percent >= 50:
        return YELLOW
    return GREEN


def bar(percent: int, width: int = 20) -> str:
    blocks = min(int(percent / 5.0), width)
    bar_str = "\u2588" * blocks + "\u2591" * (width - blocks)
    return f"{color_for(percent)}[{bar_str}]{RESET}"


def fmt_seconds(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h {seconds % 3600 // 60}m"
    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    return f"{days}d {hours}h"


USAGE_LABELS = {
    "rollingUsage": "Rolling (5h)  ",
    "weeklyUsage": "Weekly        ",
    "monthlyUsage": "Monthly       ",
}

USAGE_ORDER = ["rollingUsage", "weeklyUsage", "monthlyUsage"]


async def fetch_api(api_key: str) -> dict:
    url = "https://opencode.ai/zen/go/v1/usage"
    headers = {"Authorization": f"Bearer {api_key}"}
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers=headers, timeout=30)
        if resp.status_code in (401, 403):
            print(f"Error: HTTP {resp.status_code} — invalid API key (check OPENCODE_GO_API_KEY)")
            sys.exit(1)
        if resp.status_code == 404:
            print(
                f"Error: usage API endpoint not live yet (HTTP 404).\n"
                f"Use workspace ID + auth cookie instead — see setup instructions\n"
                f"with: opencode-go-usage"
            )
            sys.exit(1)
        print(f"Error: HTTP {resp.status_code} fetching usage from API")
        sys.exit(1)
        try:
            data = resp.json()
        except json.JSONDecodeError:
            print("Error: failed to parse JSON response from API")
            sys.exit(1)
    return data


async def fetch_html(workspace_id: str, auth_cookie: str) -> dict:
    url = f"https://opencode.ai/workspace/{workspace_id}/go"
    headers = {"Cookie": f"auth={auth_cookie}"}
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers=headers, timeout=30)
        if resp.status_code in (401, 403):
            print(f"Error: HTTP {resp.status_code} — invalid credentials (check OPENCODE_GO_WORKSPACE_ID and OPENCODE_GO_AUTH_COOKIE)")
            sys.exit(1)
        if resp.status_code != 200:
            print(f"Error: HTTP {resp.status_code} fetching usage page")
            sys.exit(1)
        html = resp.text
    return parse_html_usage(html)


_JS_OBJECT_RE = re.compile(
    r"(?:rollingUsage|weeklyUsage|monthlyUsage):\$R\[\d+\]=\s*(\{[^}]+\})"
)


def parse_html_usage(html: str) -> dict:
    matches = {}
    for match in _JS_OBJECT_RE.finditer(html):
        key = match.group(0).split(":")[0]
        obj_text = match.group(1)
        parsed = _parse_js_object(obj_text)
        if parsed is not None:
            matches[key] = parsed

    if not matches:
        print("Error: could not find usage data in the page. The HTML format may have changed.")
        sys.exit(1)

    # Ensure we have at least the core keys
    missing = [k for k in USAGE_ORDER if k not in matches]
    if missing:
        print(f"Warning: could not find {', '.join(missing)} usage data")
    return matches


def _parse_js_object(text: str) -> dict | None:
    """Parse a JavaScript-style object literal with unquoted keys into a Python dict."""
    result = {}
    pair_re = re.compile(
        r"(\w+)\s*:\s*("
        r'"[^"]*"'
        r"|'[^']*'"
        r"|-?\d+\.?\d*"
        r"|true|false|null"
        r"|\w+"
        r")"
    )
    for m in pair_re.finditer(text):
        key = m.group(1)
        val = m.group(2)
        if val == "true":
            result[key] = True
        elif val == "false":
            result[key] = False
        elif val == "null":
            result[key] = None
        elif (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            result[key] = val[1:-1]
        else:
            try:
                result[key] = int(val)
            except ValueError:
                try:
                    result[key] = float(val)
                except ValueError:
                    result[key] = val

    return result if result else None

def format_output(data: dict) -> str:
    lines: list[str] = ["OpenCode Go Usage:"]
    for key in USAGE_ORDER:
        entry = data.get(key)
        if entry is None:
            lines.append(f"  {USAGE_LABELS[key]}: (no data)")
            continue
        pct = entry.get("usagePercent", 0)
        reset_sec = entry.get("resetInSec", 0)
        pct_int = int(pct) if isinstance(pct, (int, float)) else 0
        reset_int = int(reset_sec) if isinstance(reset_sec, (int, float)) else 0

        lines.append(f"  {USAGE_LABELS[key]}: {pct_int:3d}%  {bar(pct_int)}  resets in {fmt_seconds(reset_int)}")
    return "\n".join(lines)



def _load_dotenv() -> None:
    """Load .env.private from cwd, never overriding existing env vars."""
    dotenv_path = Path.cwd() / ".env.private"
    if not dotenv_path.is_file():
        return
    for line in dotenv_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = val
def main() -> None:
    parser = argparse.ArgumentParser(
        prog="opencode-go-usage",
        description="Check OpenCode Go subscription usage",
    )
    parser.add_argument("--json", action="store_true", help="Output raw JSON")
    args = parser.parse_args()

    _load_dotenv()
    api_key = os.environ.get("OPENCODE_GO_API_KEY")
    workspace_id = os.environ.get("OPENCODE_GO_WORKSPACE_ID")
    auth_cookie = os.environ.get("OPENCODE_GO_AUTH_COOKIE")

    if workspace_id and auth_cookie:
        data = asyncio.run(fetch_html(workspace_id, auth_cookie))
    elif api_key:
        data = asyncio.run(fetch_api(api_key))
    else:
        print("No credentials found.\n")
        try:
            ws = input("Workspace ID: ").strip()
            if not ws:
                print("\nGet it from https://opencode.ai/workspace/<ID>/go")
                sys.exit(1)
            cookie = input("Auth cookie: ").strip()
            if not cookie:
                print("\nGet it from DevTools (F12) → Application → Cookies → opencode.ai → auth")
                sys.exit(1)
        except (EOFError, KeyboardInterrupt):
            print()
            sys.exit(1)
        env_path = Path(".env.private")
        env_path.write_text(
            f"OPENCODE_GO_WORKSPACE_ID={ws}\nOPENCODE_GO_AUTH_COOKIE={cookie}\n"
        )
        print(f"\nSaved to {env_path.resolve()}")
        os.environ["OPENCODE_GO_WORKSPACE_ID"] = ws
        os.environ["OPENCODE_GO_AUTH_COOKIE"] = cookie
        data = asyncio.run(fetch_html(ws, cookie))

    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(format_output(data))


if __name__ == "__main__":
    main()
