"""Check the joint demo sign-in handoff in a fresh browser session."""

import argparse
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

TABLE = "research_org.finance.encumbrances"
TABLE_QUERY = re.compile(r"[?&]table=" + re.escape(TABLE) + r"(?:&|$)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", default="http://localhost:8000")
    args = parser.parse_args()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        portal = browser.new_context().new_page()
        portal.goto(args.portal)
        portal.get_by_role("button", name="Finance Analyst").click()
        featured = portal.locator(".st-key-portal_featured_section")
        linked_table = featured.locator(".st-key-ov_linked_db-budget-variance_research_org-finance-encumbrances")
        # Streamlit can retain the prior copy briefly while the login rerun settles.
        linked_table.get_by_role("button").first.click()
        link = portal.locator(f'a[href$="/api/v1/auth/demo-handoff?table={TABLE}"]')
        expect(link).to_be_visible()
        with portal.expect_popup() as popup:
            link.click()
        dictionary = popup.value
        expect(dictionary.get_by_role("button", name="Preview data", exact=True)).to_be_visible(timeout=30_000)
        expect(dictionary).to_have_url(TABLE_QUERY)
        assert "demo_handoff" not in parse_qs(urlsplit(dictionary.url).query)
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
        expect(login).to_have_url(TABLE_QUERY)
        assert "demo_handoff" not in parse_qs(urlsplit(login.url).query)
        assert other_browser.request.get(f"{args.portal}/api/v1/auth/me").json()["email"] == "finance.user@research-org.ca"
        login.locator(".dd-nav-signout").click()
        expect(login.get_by_role("link", name="Sign in through Data Portal")).to_be_visible(timeout=30_000)
        assert other_browser.request.get(f"{args.portal}/api/v1/auth/me").status == 401
        browser.close()
    print("Portal links, direct Dictionary visits, Dictionary-first sign-in, and shared sign-out passed.")


if __name__ == "__main__":
    main()
