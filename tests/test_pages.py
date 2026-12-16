"""6단계 화면: 페이지 라우트가 로그인·권한을 지키고 HTML을 돌려주는지."""
import pytest

from tests.conftest import ADMIN, JIMIN, MINHO

PAGES = ["", "/entries", "/budgets/2026-11", "/report?month=2026-11", "/settings"]


def test_anonymous_redirects_to_signin(client):
    r = client.get("/ledgers/1/entries?q=a", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/signin?next=/ledgers/1/entries%3Fq%3Da"
    assert client.get("/", follow_redirects=False).status_code == 303
    r = client.get("/signin")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert client.get("/signup").status_code == 200


def test_signin_next_must_be_local(client):
    r = client.get("/signin?next=//evil.example.com/x")
    assert "evil.example.com" not in r.text


@pytest.mark.parametrize("path", PAGES)
def test_member_pages(fresh_ledger, path):
    for c in (fresh_ledger.owner, fresh_ledger.viewer):
        r = c.get(f"/ledgers/{fresh_ledger.id}{path}")
        assert r.status_code == 200, (path, r.text[:300])
        assert f'data-ledger-id="{fresh_ledger.id}"' in r.text


def test_viewer_sees_no_write_buttons(fresh_ledger):
    owner = fresh_ledger.owner.get(f"/ledgers/{fresh_ledger.id}").text
    viewer = fresh_ledger.viewer.get(f"/ledgers/{fresh_ledger.id}").text
    assert 'data-role="OWNER"' in owner and 'data-role="VIEWER"' in viewer
    assert 'data-new="EXPENSE"' in owner and 'data-new="EXPENSE"' not in viewer


def test_budgets_redirects_to_month(fresh_ledger):
    r = fresh_ledger.owner.get(f"/ledgers/{fresh_ledger.id}/budgets", follow_redirects=False)
    assert r.status_code in (302, 303, 307)
    assert r.headers["location"].startswith(f"/ledgers/{fresh_ledger.id}/budgets/")


def test_non_member_gets_error_page(fresh_ledger, make_client):
    r = make_client(MINHO).get(f"/ledgers/{fresh_ledger.id}/entries")
    assert r.status_code in (403, 404)
    assert "text/html" in r.headers["content-type"]


def test_bad_path_values(fresh_ledger):
    c = fresh_ledger.owner
    assert c.get(f"/ledgers/{fresh_ledger.id}/budgets/2026-1").status_code == 422
    assert c.get(f"/ledgers/{fresh_ledger.id}/entries/0").status_code == 422


def test_admin_page_only_for_admin(make_client):
    assert make_client(JIMIN).get("/admin").status_code == 403
    assert make_client(ADMIN).get("/admin").status_code == 200


def test_static_files(client):
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/static/vendor/chart.umd.min.js").status_code == 200
