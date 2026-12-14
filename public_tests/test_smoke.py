"""
Public smoke tests - a SMALL subset of the acceptance suite, so you can check you have read the
contract correctly and your app is wired to the mock services. Passing these does not mean you
will pass the full suite: edge cases, concurrency, security and integration failure modes are
checked by tests you cannot see.
"""
import pytest
from conftest import lodge, advance_to_warehouse

CATEGORY = "Public smoke tests"


@pytest.mark.weight(1)
def test_health(api):
    """Health endpoint"""
    assert api.c.get("/api/health").json() == {"status": "ok"}


@pytest.mark.weight(1)
def test_order_webhook_and_customer_login(api, customer):
    """Signed webhook stores an order; customer logs in by OTP and sees it"""
    orders = api.req("GET", "/api/me/orders", customer["token"]).json()["orders"]
    assert customer["order"]["id"] in [o["order_id"] for o in orders]


@pytest.mark.weight(1)
def test_lodge_return_with_refund(api, customer):
    """Lodging a RETURN gives a LODGED ticket with a refund breakdown (DL order, 1 shirt)"""
    t = lodge(api, customer)
    assert t["status"] == "LODGED"
    assert t["refund"]["amount_paise"] == 129900
    assert t["refund"]["lines"][0]["igst_paise"] == 6186


@pytest.mark.weight(1)
def test_staff_can_list_and_approve(api, customer, staff):
    """Staff login, list tickets, SUPPORT approves to WAREHOUSE_PENDING"""
    t = lodge(api, customer)
    r = api.req("GET", "/api/staff/tickets", staff["SUPPORT"], params={"q": customer["order"]["name"]})
    assert r.status_code == 200 and r.json()["total"] == 1
    advance_to_warehouse(api, staff, t)


@pytest.mark.weight(1)
def test_courier_rates_reach_mock(api, customer, staff, mock):
    """Courier rates are fetched from both mock couriers"""
    t = lodge(api, customer)
    advance_to_warehouse(api, staff, t)
    r = api.req("GET", f"/api/staff/tickets/{t['id']}/courier-rates", staff["WAREHOUSE"])
    assert r.status_code == 200 and len(r.json()["rates"]) == 2
    assert mock.calls("ithink.rates") and mock.calls("shipdelight.rates")
