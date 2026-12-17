"""Measure visible search latency in the joint demo using the Finance persona."""

import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import BrowserContext, Locator, Page, sync_playwright
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg


def wait_visible(locator: Locator) -> None:
    """Keep sampling intervals short so retry backoff doesn't dominate measured latency."""
    deadline = perf_counter() + 20
    while not locator.is_visible():
        if perf_counter() >= deadline:
            raise TimeoutError(f"Search element did not appear: {locator}")
        sleep(0.01)


def watch_runs(page: Page) -> list[int]:
    """Record completion types only. Never retain session or search payloads."""
    completed = []

    def received(frame: str | bytes) -> None:
        if isinstance(frame, bytes):
            message = ForwardMsg.FromString(frame)
            if message.HasField("script_finished"):
                completed.append(message.script_finished)

    def attach(ws) -> None:
        if "_stcore/stream" in ws.url:
            ws.on("framereceived", received)

    page.on("websocket", attach)
    return completed


def expect_run(page: Page, completed: list[int], expected: int, step: str) -> None:
    deadline = perf_counter() + 10
    while not completed and perf_counter() < deadline:
        page.wait_for_timeout(10)
    if completed != [expected]:
        actual = [ForwardMsg.ScriptFinishedStatus.Name(status) for status in completed]
        raise AssertionError(f"{step}: expected {ForwardMsg.ScriptFinishedStatus.Name(expected)}, got {actual}")
    completed.clear()


def watch_launch(page: Page, started: float, widget: str, marks: dict[str, int]) -> None:
    """Time browser-to-server startup. Keep timestamps only, never frame contents."""
    input_key = b"dd_catalog_autocomplete" if widget == "catalog_search" else widget.encode()

    def receive(frame: str | bytes) -> None:
        if isinstance(frame, bytes) and input_key in frame:
            marks.setdefault("input_received_ms", round((perf_counter() - started) * 1000))

    def attach(socket) -> None:
        if "_stcore/stream" in socket.url:
            marks.setdefault("websocket_started_ms", round((perf_counter() - started) * 1000))
            socket.on("framereceived", receive)

    page.on("websocket", attach)


def read_launch_resources(page: Page) -> dict[str, int]:
    """Read browser timing and transfer sizes without retaining resource URLs."""
    return page.evaluate("""() => {
        const navigation = performance.getEntriesByType('navigation')[0];
        const resources = performance.getEntriesByType('resource');
        return {
            document_ttfb_ms: Math.round(navigation.responseStart - navigation.requestStart),
            javascript_wire_bytes: resources
                .filter(entry => new URL(entry.name).pathname.endsWith('.js'))
                .reduce((total, entry) => total + entry.transferSize, 0)
        };
    }""")


def check_paging(page: Page, field: Locator, widget: str, runs: list[int]) -> None:
    """Exercise filter and paging callbacks using a query with more than 25 matches."""
    fragment = ForwardMsg.FINISHED_FRAGMENT_RUN_SUCCESSFULLY
    dictionary = widget == "catalog_search"
    if not dictionary:
        page.locator(".st-key-search_scope_pill_tables button").click()
        expect_run(page, runs, fragment, "Portal tables filter")
    field.fill("research_org.finance.")
    field.press("Enter")
    expect_run(page, runs, fragment, f"{widget} broad search")
    page.get_by_role("button", name="Next →" if dictionary else "Next datasets").first.click()
    expect_run(page, runs, fragment, f"{widget} page two")
    page.get_by_text("Page 2 of" if dictionary else "Showing datasets 26–50").first.wait_for()
    if dictionary:
        field.fill("encumbrances")
        page.get_by_role("option", name="research_org.finance.encumbrances", exact=True).wait_for()
        expect_run(page, runs, fragment, "Dictionary suggestions from page two")
        field.press("ArrowDown")
        field.press("Enter")
        page.get_by_role("button", name="Preview data", exact=True).wait_for()
        deadline = perf_counter() + 10
        while ForwardMsg.FINISHED_SUCCESSFULLY not in runs:
            if perf_counter() >= deadline:
                raise AssertionError("Dictionary did not finish opening detail")
            page.wait_for_timeout(10)
        runs.clear()
        field.fill("account_codes")
        table = "research_org.finance.account_codes"
        page.get_by_role("option", name=table, exact=True).wait_for()
        expect_run(page, runs, fragment, "Dictionary suggestions from detail")
        field.press("ArrowDown")
        field.press("Enter")
        page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get("table") == [table])
        page.get_by_role("button", name="Preview data", exact=True).wait_for()


def measure(
    context: BrowserContext, url: str, widget: str, check_fragments: bool = False,
    launch: dict[str, int] | None = None,
) -> dict[str, int]:
    page = context.new_page()
    runs = watch_runs(page) if check_fragments else None
    try:
        start = perf_counter()
        if launch is not None:
            watch_launch(page, start, widget, launch)
        page.goto(url.rstrip("/") + "/?tab=search", wait_until="domcontentloaded")
        field = page.locator("#dd-catalog-search" if widget == "catalog_search" else f".st-key-{widget} input").first
        wait_visible(field)
        times = {"input": round((perf_counter() - start) * 1000)}
        if launch is not None:
            launch["input_visible_ms"] = times["input"]
            launch.update(read_launch_resources(page))
        if runs is not None:
            expect_run(page, runs, ForwardMsg.FINISHED_SUCCESSFULLY, widget)
        # Alternate queries so the previous result cannot satisfy the next wait.
        for name, query in (("first", "encumbrances"), ("second", "account_codes"), ("repeat", "encumbrances")):
            full_name = f"research_org.finance.{query}"
            # A suggestion can contain the exact result name before submission.
            results = page.get_by_test_id("stMarkdownContainer") if widget == "catalog_search" else page
            target = results.get_by_text(full_name, exact=True).first
            target.wait_for(state="hidden")
            suggestion_start = perf_counter()
            field.fill(query)
            if widget == "catalog_search":
                options = page.locator("#dd-catalog-suggestions [role=option]")
                wait_visible(page.get_by_role("option", name=full_name, exact=True).first)
                times[f"suggest_{name}"] = round((perf_counter() - suggestion_start) * 1000)
                if options.count() > 10:
                    raise AssertionError("Dictionary suggestion limit exceeded")
                if runs is not None:
                    expect_run(page, runs, ForwardMsg.FINISHED_FRAGMENT_RUN_SUCCESSFULLY, "Dictionary suggestions")
            start = perf_counter()
            field.press("Enter")
            wait_visible(target)
            times[name] = round((perf_counter() - start) * 1000)
            if runs is not None:
                expect_run(page, runs, ForwardMsg.FINISHED_FRAGMENT_RUN_SUCCESSFULLY, f"{widget} {name}")
        if runs is not None:
            check_paging(page, field, widget, runs)
        return times
    finally:
        page.close()


def check_workspaces(context: BrowserContext, portal: str) -> None:
    page = context.new_page()
    try:
        page.goto(portal.rstrip("/") + "/?tab=workspaces")
        page.locator("[class*=st-key-db_tbl_db-budget-variance] button").first.wait_for()
    finally:
        page.close()


def summarize(samples: list[dict[str, int]]) -> dict:
    metrics = {}
    for key in samples[0]:
        values = sorted(sample[key] for sample in samples)
        metrics[key] = {
            "p50": median(values),
            "p95": values[(95 * len(values) + 99) // 100 - 1],
            "samples": [sample[key] for sample in samples],
        }
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", default="http://localhost:8000")
    parser.add_argument("--portal-api", help="Portal API origin when running without the demo proxy")
    parser.add_argument("--dictionary", default="http://localhost:8501")
    parser.add_argument("--check", action="store_true", help="Fail if any local demo budget is exceeded")
    parser.add_argument("--check-fragments", action="store_true", help="Require fragment-only query reruns")
    parser.add_argument("--check-workspaces", action="store_true", help="Require a Finance dashboard table link")
    parser.add_argument("--samples", type=int, default=1, help="Number of independent browser contexts")
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path")
    parser.add_argument("--trace-launch", action="store_true", help="Report browser startup stages and JavaScript transfer size")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    samples: dict[str, list[dict[str, int]]] = {"portal": [], "dictionary": []}
    launches: dict[str, list[dict[str, int]]] = {"portal": [], "dictionary": []}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for index in range(args.samples):
            context = browser.new_context()
            # Overview would prime the Dictionary API before the first search.
            try:
                context.request.post(
                    (args.portal_api or args.portal).rstrip("/") + "/api/v1/auth/mock-login",
                    data={"persona": "finance"},
                    fail_on_status_code=True,
                )
                verify = index == 0 and args.check_fragments
                for app, url, widget in (
                    ("portal", args.portal, "search_query_input"),
                    ("dictionary", args.dictionary, "catalog_search"),
                ):
                    launch: dict[str, int] | None = {} if args.trace_launch else None
                    samples[app].append(measure(context, url, widget, verify, launch))
                    if launch is not None:
                        launches[app].append(launch)
                if index == 0 and args.check_workspaces:
                    check_workspaces(context, args.portal)
            finally:
                context.close()
        browser.close()
    payload = {"milliseconds": {app: summarize(rows) for app, rows in samples.items()}}
    if args.trace_launch:
        payload["launch"] = launches
    report = json.dumps(payload, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)
    budgets = {"input": 500, "first": 250, "second": 150, "repeat": 150}
    if args.check and any(
        summarize(rows)[key]["p95"] >= limit
        for rows in samples.values() for key, limit in budgets.items()
    ):
        raise SystemExit("Search latency exceeded the demo budget")


if __name__ == "__main__":
    main()
