"""Verify Portal-to-Dictionary demo sign-in over the configured backchannel."""

import argparse
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from streamlit.testing.v1 import AppTest

TABLE = "research_org.finance.encumbrances"


def get_code(portal: str, persona: str) -> str:
    with httpx.Client(base_url=portal, timeout=20, trust_env=False) as browser:
        browser.post("/api/v1/auth/mock-login", json={"persona": persona}).raise_for_status()
        redirect = browser.get("/api/v1/auth/demo-handoff", params={"table": TABLE})
        assert redirect.status_code == 303
        query = parse_qs(urlsplit(redirect.headers["location"]).query)
        assert set(query) == {"demo_handoff"}
        return query["demo_handoff"][0]


def open_dictionary(code: str) -> AppTest:
    app_path = Path(__file__).resolve().parents[1] / "app.py"
    app = AppTest.from_file(str(app_path), default_timeout=30)
    app.query_params["demo_handoff"] = code
    app.run()
    assert not app.exception, app.exception
    assert "demo_handoff" not in app.query_params
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    finance_code = get_code(args.portal, "finance")
    finance = open_dictionary(finance_code)
    assert finance.session_state["user_email"] == "finance.user@research-org.ca"
    assert any(button.key == f"preview_{TABLE}" for button in finance.button)

    replay = open_dictionary(finance_code)
    assert not replay.session_state["authenticated"]
    assert replay.warning

    hr = open_dictionary(get_code(args.portal, "hr"))
    assert hr.session_state["user_email"] == "hr.user@research-org.ca"
    assert hr.error
    assert not any(button.key == f"preview_{TABLE}" for button in hr.button)
    print("Demo sign-in opens the authorized table, rejects replay, and checks the handed-off persona's access.")


if __name__ == "__main__":
    main()
