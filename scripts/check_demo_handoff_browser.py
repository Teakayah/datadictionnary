"""Check the joint demo sign-in handoff in a fresh browser session."""

import argparse
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

TABLE = "research_org.finance.encumbrances"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", default="http://localhost:8000")
    args = parser.parse_args()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        portal = browser.new_context().new_page()
        portal.goto(args.portal)
        portal.get_by_role("button", name="Finance Analyst").click()
        search = portal.locator("#overview-search-input")
        search.fill("Encumbrances")
        search.press("Enter")
        link = portal.get_by_role("link", name="Open Encumbrances in Data Dictionary").first
        expect(link).to_have_attribute("href", f"/api/v1/auth/demo-handoff?table={TABLE}")
        with portal.expect_popup() as popup:
            link.click()
        dictionary = popup.value
        expect(dictionary.get_by_role("button", name="Preview data", exact=True)).to_be_visible(timeout=30_000)
        assert parse_qs(urlsplit(dictionary.url).query) == {"table": [TABLE]}
        assert not dictionary.get_by_role("button", name="Sign in", exact=True).count()
        direct_link = f"{dictionary.url.split('?', 1)[0]}?{urlencode({'table': TABLE})}"
        direct = portal.context.new_page()
        direct.goto(direct_link)
        expect(direct.get_by_role("button", name="Preview data", exact=True)).to_be_visible(timeout=30_000)

        other_browser = browser.new_context()
        dictionary_first = other_browser.new_page()
        dictionary_first.goto(direct_link)
        with dictionary_first.expect_popup() as login_popup:
            dictionary_first.get_by_role("link", name="Sign in through Data Portal").click()
        login = login_popup.value
        login.get_by_role("button", name="Finance Analyst").click()
        expect(login.get_by_role("button", name="Preview data", exact=True)).to_be_visible(timeout=30_000)
        assert parse_qs(urlsplit(login.url).query) == {"table": [TABLE]}
        assert other_browser.request.get(f"{args.portal}/api/v1/auth/me").json()["email"] == "finance.user@research-org.ca"
        login.locator(".dd-nav-signout").click()
        expect(login.get_by_role("link", name="Sign in through Data Portal")).to_be_visible(timeout=30_000)
        assert other_browser.request.get(f"{args.portal}/api/v1/auth/me").status == 401
        browser.close()
    print("Portal links, direct Dictionary visits, Dictionary-first sign-in, and shared sign-out passed.")


if __name__ == "__main__":
    main()
