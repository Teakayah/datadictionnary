"""Smoke-test a running joint demo using its Portal and Dictionary HTTP APIs."""

import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from check_joint_recovery import RECOVERY_TABLE

PERSONAS = json.loads(
    (Path(__file__).resolve().parents[1] / "src/demo/personas.json").read_text(encoding="utf-8")
)



def fetch(url, token=None, body=None, *, expected_status=200, extra_headers=None):
    headers = dict(extra_headers or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urlopen(request, timeout=20) as response:
            assert response.status == expected_status, url
            return json.load(response)
    except HTTPError as error:
        assert error.code == expected_status, f"{url}: expected {expected_status}, got {error.code}"
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal", default="http://127.0.0.1:8000")
    parser.add_argument("--dictionary-api", default="http://127.0.0.1:8080")
    preference = parser.add_mutually_exclusive_group()
    preference.add_argument("--pin-test-table", action="store_true")
    preference.add_argument("--expect-test-pin", action="store_true")
    args = parser.parse_args()
    portal = args.portal.rstrip("/") + "/api/v1"
    dictionary = args.dictionary_api.rstrip("/") + "/api/v1"
    assert {persona["id"] for persona in fetch(f"{portal}/auth/personas")} == set(PERSONAS)

    visible = {}
    tokens = {}
    table = "research_org.finance.encumbrances"
    for persona, profile in PERSONAS.items():
        login = fetch(f"{portal}/auth/mock-login", body={"persona": persona})
        token = tokens[persona] = login["access_token"]
        assert login["user"]["groups"] == profile["groups"], persona
        assert login["user"]["email"] == profile["email"], persona
        bootstrap = fetch(f"{portal}/portal/bootstrap", token)
        assert bootstrap["dictionary_catalog_available"], persona
        portal_tables = {row["full_name"] for row in bootstrap["tables"]}
        dictionary_tables = {row["full_name"] for row in fetch(f"{dictionary}/tables", token)}
        assert portal_tables == dictionary_tables, persona
        seen_search_ids: set[str] = set()
        for offset in (0, 25):
            query = "Research_Org"
            portal_params = urlencode({"q": query, "dataset_offset": offset, "dataset_limit": 25})
            dictionary_params = urlencode({"q": query, "offset": offset, "limit": 25})
            portal_search = fetch(f"{portal}/portal/search?{portal_params}", token)
            dictionary_search = fetch(f"{dictionary}/search/datasets?{dictionary_params}", token)
            expected_names = [result["full_name"] for result in dictionary_search["results"]]
            assert portal_search["dictionary_catalog_available"], persona
            assert portal_search["dataset_total_count"] == dictionary_search["total_count"] == len(dictionary_tables), persona
            assert [result["full_name"] for result in portal_search["tables"]] == expected_names, persona
            assert len(expected_names) == len(set(expected_names)) == 25 and set(expected_names) <= dictionary_tables
            assert seen_search_ids.isdisjoint(expected_names), persona
            seen_search_ids.update(expected_names)
        if persona in ("finance", "admin"):
            pinned_tables = [
                item["asset_id"]
                for item in bootstrap["pinned_items"]
                if item["asset_type"] == "table"
            ]
            assert pinned_tables, f"{persona}: expected default pinned tables"
            assert all(tbl in portal_tables for tbl in pinned_tables), (
                f"{persona}: dropped pinned tables: {[t for t in pinned_tables if t not in portal_tables]}"
            )
        if persona == "finance" and (args.pin_test_table or args.expect_test_pin):
            assert RECOVERY_TABLE in portal_tables
            has_recovery_pin = any(
                item["asset_type"] == "table" and item["asset_id"] == RECOVERY_TABLE
                for item in bootstrap["pinned_items"]
            )
            assert has_recovery_pin == args.expect_test_pin, "Unexpected recovery pin state."
        checked_linked: set[str] = set()
        for dashboard in bootstrap["dashboards"]:
            if not dashboard.get("has_access"):
                continue
            for linked_table in dashboard.get("linked_tables", []):
                if linked_table in checked_linked:
                    continue
                linked_path = "/".join(quote(part, safe="") for part in linked_table.split("."))
                linked_detail = fetch(f"{portal}/portal/tables/{linked_path}", token)
                assert linked_detail["full_name"] == linked_table and linked_detail["columns"], (
                    f"{persona}: linked table {linked_table} returned invalid detail"
                )
                checked_linked.add(linked_table)
        visible[persona] = portal_tables

    assert len(visible["admin"]) == 2400
    assert len({frozenset(tables) for tables in visible.values()}) == len(PERSONAS)
    for persona in set(PERSONAS) - {"admin"}:
        assert 600 <= len(visible[persona]) < 2400, persona
        assert any(not name.startswith(f"research_org.{persona}.") for name in visible[persona]), persona

    finance_token = tokens["finance"]
    path = "/".join(quote(part, safe="") for part in table.split("."))
    detail = fetch(f"{portal}/portal/tables/{path}", finance_token)
    assert detail["full_name"] == table and detail["columns"]
    assert detail.get("domain") == "Finance", detail
    assert any(detail.get(field) for field in ("description", "steward_email", "dq_score")), detail
    dict_detail = fetch(f"{dictionary}/tables/{path}", finance_token)
    assert dict_detail["full_name"] == table and dict_detail["columns"]
    assert dict_detail.get("domain") == "Finance", dict_detail
    assert any(dict_detail.get(field) for field in ("description", "steward_email", "dq_score")), dict_detail
    assert urlsplit(detail["dd_app_link"]).query == f"table={table}"
    search = fetch(f"{portal}/portal/search?{urlencode({'q': 'Encumbrances'})}", finance_token)
    assert any(result["full_name"] == table for result in search["tables"])
    dict_search = fetch(f"{dictionary}/search?{urlencode({'q': 'Encumbrances'})}", finance_token)
    assert any(result["full_name"] == table for result in dict_search)
    if args.pin_test_table:
        shelf = fetch(f"{portal}/portal/preferences", finance_token, body={
            "asset_type": "table", "asset_id": RECOVERY_TABLE, "pref_type": "pin",
        })
        assert any(item["asset_id"] == RECOVERY_TABLE for item in shelf["pinned_items"])

    denied = sorted(visible["admin"] - visible["finance"])[0]
    path = "/".join(quote(part, safe="") for part in denied.split("."))
    fetch(f"{portal}/portal/tables/{path}", finance_token, expected_status=404)
    fetch(f"{dictionary}/tables/{path}", finance_token, expected_status=404)
    fetch(f"{dictionary}/tables", "mock-unknown", expected_status=401)
    print("All five personas have matching catalog access and ordered dataset pages. Search, details, and denied access passed.")


if __name__ == "__main__":
    main()
