# Copyright 2019-2025 SURF.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import re
from datetime import UTC, datetime

import pytest

import aruba_client.subscriptions as subs_mod
from aruba_client import (
    ArubaClientError,
    ArubaCustomerNotFoundError,
    DeviceSubscriptions,
    Subscription,
    TenantSubscription,
    get_device_subscriptions,
    get_expiring_subscriptions,
    get_msp_subscriptions,
    get_subscriptions,
)

FAKE_OAUTH_URL = "https://global.api.greenlake.hpe.com/authorization/v2/oauth2"
MSP_TOKEN_RESPONSE = {"access_token": "msp-tok", "expires_in": 7200}
TENANTS_RESPONSE = {
    "items": [
        {"id": "aaaa-bbbb-cccc", "workspaceName": "ExampleUni"},
        {"id": "1111-2222-3333", "workspaceName": "DemoCollege"},
    ]
}
NOW = datetime(2026, 12, 9, tzinfo=UTC)

POOL = [
    {
        "id": "sub-1",
        "key": "KEY1",
        "subscriptionType": "CENTRAL_AP",
        "subscriptionStatus": "STARTED",
        "sku": "Q9Y58-EVALS",
        "skuDescription": "Foundation AP eval",
        "tier": "FOUNDATION_AP",
        "tierDescription": "Foundation AP",
        "quantity": "3500",
        "availableQuantity": "12",
        "isEval": True,
        "startTime": "2026-11-30T00:00:00.000Z",
        "endTime": "2026-12-31T18:30:00.000Z",
        "tags": {"EXAMPLE": "EXAMPLE"},
    },
    {
        "id": "sub-2",
        "key": "KEY2",
        "subscriptionType": "CENTRAL_SWITCH",
        "subscriptionStatus": "STARTED",
        "quantity": "10",
        "availableQuantity": "0",
        "isEval": False,
        "startTime": "2023-01-01T00:00:00.000Z",
        "endTime": "2030-01-01T00:00:00.000Z",
        "tags": {},
    },
]


def _device_sub(sub_id: str, key: str, end: str, tier: str = "FOUNDATION_AP") -> dict:
    return {"id": sub_id, "key": key, "startTime": "2023-01-01T00:00:00.000Z", "endTime": end, "tier": tier}


DEVICES = [
    {"deviceType": "IAP", "subscription": [_device_sub("sub-2", "KEY2", "2030-01-01T00:00:00.000Z", "SWITCH")]},
    {"deviceType": "IAP", "subscription": [_device_sub("sub-1", "KEY1", "2026-12-31T18:30:00.000Z")]},
    {"deviceType": "AP", "subscription": [_device_sub("sub-1", "KEY1", "2026-12-31T18:30:00.000Z")]},
    {"deviceType": "SWITCH", "subscription": []},
    # Not in the pool (e.g. another MSP's key): still listed, without details. Already expired.
    {"deviceType": "GATEWAY", "subscription": [_device_sub("sub-x", "KEYX", "2026-01-01T00:00:00.000Z")]},
]


def _page(items: list[dict], total: int | None = None, offset: int = 0) -> dict:
    return {"items": items, "count": len(items), "offset": offset, "total": len(items) if total is None else total}


@pytest.fixture(autouse=True)
def _clear_caches():
    import aruba_client.client as mod

    mod._msp_token_cache.clear()
    mod._workspace_cache = {}
    mod._workspace_cache_expiry = 0.0
    yield
    mod._msp_token_cache.clear()
    mod._workspace_cache = {}
    mod._workspace_cache_expiry = 0.0


@pytest.fixture()
def msp_env(monkeypatch):
    monkeypatch.setenv("ARUBA_MSP_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("ARUBA_MSP_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("ARUBA_MSP_WORKSPACE_ID", "abc123")
    monkeypatch.setenv("ARUBA_GREENLAKE_OAUTH_URL", FAKE_OAUTH_URL)


@pytest.fixture()
def greenlake(msp_env, httpx_mock):
    """Token + tenant lookup + one page of devices and pool."""
    httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
    httpx_mock.add_response(url=re.compile(r".*/msp-tenants"), json=TENANTS_RESPONSE)
    httpx_mock.add_response(url=re.compile(r".*/devices/v1/devices.*"), json=_page(DEVICES))
    httpx_mock.add_response(url=re.compile(r".*/subscriptions/v1/subscriptions.*"), json=_page(POOL))
    return httpx_mock


class TestSubscriptionModel:
    def test_parses_string_quantities_and_dates(self):
        sub = Subscription.from_raw(POOL[0])
        assert sub.quantity == 3500
        assert sub.available_quantity == 12
        assert sub.is_eval is True
        assert sub.status == "STARTED"
        assert sub.subscription_type == "CENTRAL_AP"
        assert sub.end_time == datetime(2026, 12, 31, 18, 30, tzinfo=UTC)
        assert sub.tags == {"EXAMPLE": "EXAMPLE"}

    def test_missing_and_garbled_fields(self):
        sub = Subscription.from_raw({"id": "x", "quantity": "n/a", "endTime": "not a date"})
        assert sub.quantity == 0
        assert sub.end_time is None
        assert sub.start_time is None

    def test_tenant_subscription_days_remaining(self):
        ts = TenantSubscription.from_raw({"subscription": _device_sub("s", "K", "2026-12-31T18:30:00.000Z")})
        assert ts.days_remaining(NOW) == 22
        assert not ts.is_expired(NOW)
        assert ts.is_expired(datetime(2027, 1, 1, tzinfo=UTC))
        assert ts.details is None

    def test_no_end_time(self):
        ts = TenantSubscription.from_raw({"subscription": {"id": "s"}})
        assert ts.days_remaining(NOW) is None
        assert not ts.is_expired(NOW)


class TestGetSubscriptions:
    def test_groups_devices_per_subscription_and_joins_pool(self, greenlake):
        result = get_subscriptions("exampleuni").parsed()

        assert [s.key for s in result] == ["KEYX", "KEY1", "KEY2"]  # soonest-ending first
        expired, eval_sub, switch_sub = result
        assert eval_sub.device_count == 2
        assert eval_sub.device_types == ["AP", "IAP"]
        assert eval_sub.details is not None
        assert eval_sub.details.sku == "Q9Y58-EVALS"
        assert switch_sub.device_count == 1
        assert expired.details is None

    def test_filters_devices_on_tenant_workspace(self, greenlake):
        get_subscriptions("ExampleUni")

        device_request = next(r for r in greenlake.get_requests() if "/devices/v1/devices" in str(r.url))
        assert device_request.url.params["filter"] == "tenantWorkspaceId eq 'aaaabbbbcccc'"
        assert device_request.headers["Authorization"] == "Bearer msp-tok"

    def test_raw_rows(self, greenlake):
        raw = get_subscriptions("ExampleUni").raw
        row = next(r for r in raw if r["subscription"]["key"] == "KEY1")
        assert row["deviceCount"] == 2
        assert row["details"]["id"] == "sub-1"

    def test_unknown_customer(self, msp_env, httpx_mock):
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/msp-tenants"), json=TENANTS_RESPONSE)

        with pytest.raises(ArubaCustomerNotFoundError):
            get_subscriptions("Nope")

    def test_forbidden_mentions_permission(self, msp_env, httpx_mock):
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/subscriptions/v1/subscriptions.*"), status_code=403, text="no")

        with pytest.raises(ArubaClientError, match=r"\(403\).*subscription\.read"):
            get_msp_subscriptions()

    def test_unauthorized(self, msp_env, httpx_mock):
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(
            url=re.compile(r".*/subscriptions/v1/subscriptions.*"),
            status_code=401,
            json={"errorCode": "HPE_GL_DM_INVALID_ACCOUNT"},
        )

        with pytest.raises(ArubaClientError, match=r"\(401\).*HPE_GL_DM_INVALID_ACCOUNT"):
            get_msp_subscriptions()


class TestPagination:
    def test_msp_pool_follows_offsets(self, msp_env, httpx_mock, monkeypatch):
        monkeypatch.setattr(subs_mod, "SUBSCRIPTIONS_PAGE_SIZE", 1)
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*offset=0.*"), json=_page(POOL[:1], total=2))
        httpx_mock.add_response(url=re.compile(r".*offset=1.*"), json=_page(POOL[1:], total=2, offset=1))

        result = get_msp_subscriptions().parsed()

        assert [s.key for s in result] == ["KEY1", "KEY2"]


class TestMissingSettings:
    def test_missing_msp_settings_raises(self, monkeypatch):
        monkeypatch.setenv("ARUBA_MSP_CLIENT_ID", "")
        monkeypatch.setenv("ARUBA_MSP_CLIENT_SECRET", "")
        monkeypatch.setenv("ARUBA_MSP_WORKSPACE_ID", "")
        monkeypatch.setenv("ARUBA_GREENLAKE_OAUTH_URL", FAKE_OAUTH_URL)

        with pytest.raises(ArubaClientError, match="Missing MSP settings"):
            get_subscriptions("ExampleUni")


class TestDevicePagination:
    def test_devices_follow_offsets_and_keep_filter(self, msp_env, httpx_mock, monkeypatch):
        monkeypatch.setattr(subs_mod, "DEVICES_PAGE_SIZE", 2)
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/msp-tenants"), json=TENANTS_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/devices/v1/devices.*offset=0.*"), json=_page(DEVICES[:2], total=3))
        httpx_mock.add_response(
            url=re.compile(r".*/devices/v1/devices.*offset=2.*"), json=_page(DEVICES[2:3], total=3, offset=2)
        )
        httpx_mock.add_response(url=re.compile(r".*/subscriptions/v1/subscriptions.*"), json=_page(POOL))

        result = get_subscriptions("ExampleUni").parsed()

        assert {s.key: s.device_count for s in result} == {"KEY1": 2, "KEY2": 1}
        device_requests = [r for r in httpx_mock.get_requests() if "/devices/v1/devices" in str(r.url)]
        assert [r.url.params["offset"] for r in device_requests] == ["0", "2"]
        assert all(r.url.params["filter"] == "tenantWorkspaceId eq 'aaaabbbbcccc'" for r in device_requests)

    def test_forbidden_on_devices_does_not_blame_subscription_permission(self, msp_env, httpx_mock):
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/msp-tenants"), json=TENANTS_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/devices/v1/devices.*"), status_code=403, text="no")

        with pytest.raises(ArubaClientError, match=r"GreenLake devices failed \(403\)") as exc:
            get_subscriptions("ExampleUni")
        assert "subscription.read" not in str(exc.value)


class TestOrderingAndTimezones:
    def test_missing_end_time_sorts_last(self, msp_env, httpx_mock):
        devices = [
            {"deviceType": "AP", "subscription": [{"id": "no-end", "key": "NOEND"}]},
            # Same instant style but a different format: must sort by date, not by text.
            {"deviceType": "AP", "subscription": [_device_sub("late", "LATE", "2027-01-01T00:00:00Z")]},
            {"deviceType": "AP", "subscription": [_device_sub("early", "EARLY", "2026-12-31T23:00:00.000-02:00")]},
        ]
        httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/msp-tenants"), json=TENANTS_RESPONSE)
        httpx_mock.add_response(url=re.compile(r".*/devices/v1/devices.*"), json=_page(devices))
        httpx_mock.add_response(url=re.compile(r".*/subscriptions/v1/subscriptions.*"), json=_page([]))

        # 2026-12-31T23:00-02:00 is 2027-01-01T01:00Z, so it ends after "LATE".
        assert [s.key for s in get_subscriptions("ExampleUni").parsed()] == ["LATE", "EARLY", "NOEND"]

    def test_offsetless_timestamp_is_utc(self):
        ts = TenantSubscription.from_raw({"subscription": _device_sub("s", "K", "2026-12-31T00:00:00")})
        assert ts.end_time == datetime(2026, 12, 31, tzinfo=UTC)
        assert ts.days_remaining(NOW) == 22

    def test_naive_now_is_utc(self):
        ts = TenantSubscription.from_raw({"subscription": _device_sub("s", "K", "2026-12-31T18:30:00.000Z")})
        naive_now = datetime(2026, 12, 9)
        assert ts.days_remaining(naive_now) == 22
        assert not ts.is_expired(naive_now)

    def test_expiring_accepts_naive_now(self, greenlake):
        result = get_expiring_subscriptions("ExampleUni", 90, now=datetime(2026, 12, 9))
        assert [s.key for s in result] == ["KEYX", "KEY1"]


class TestGetExpiringSubscriptions:
    def test_within_window_includes_expired(self, greenlake):
        result = get_expiring_subscriptions("ExampleUni", 90, now=NOW)
        assert [s.key for s in result] == ["KEYX", "KEY1"]

    def test_short_window(self, greenlake):
        result = get_expiring_subscriptions("ExampleUni", 10, now=NOW)
        assert [s.key for s in result] == ["KEYX"]


# GreenLake device rows with the fields get_device_subscriptions reads (shape checked against the live API).
SERIAL_DEVICES = [
    {
        "serialNumber": "CNAA000001",
        "macAddress": "aa:bb:cc:00:00:01",
        "deviceName": "EX-AP-0-01",
        "model": "AP-535",
        "deviceType": "AP",
        "subscription": [_device_sub("sub-1", "KEY1", "2026-12-31T18:30:00.000Z")],
    },
    {
        # Renewed: the old (eval) and the new subscription are both listed.
        "serialNumber": "CNAA000002",
        "macAddress": "aa:bb:cc:00:00:02",
        "deviceName": "EX-AP-0-02",
        "model": "AP-535",
        "deviceType": "AP",
        "subscription": [
            _device_sub("sub-1", "KEY1", "2026-12-31T18:30:00.000Z"),
            _device_sub("sub-2", "KEY2", "2030-01-01T00:00:00.000Z"),
        ],
    },
    {"serialNumber": "CNAA000003", "deviceType": "AP", "subscription": []},
]


def _greenlake_devices(httpx_mock, devices, *, with_pool=True):
    httpx_mock.add_response(url=re.compile(r".*/oauth2/abc123/token"), json=MSP_TOKEN_RESPONSE)
    httpx_mock.add_response(url=re.compile(r".*/msp-tenants"), json=TENANTS_RESPONSE)
    httpx_mock.add_response(url=re.compile(r".*/devices/v1/devices.*"), json=_page(devices))
    if with_pool:
        httpx_mock.add_response(url=re.compile(r".*/subscriptions/v1/subscriptions.*"), json=_page(POOL))


class TestGetDeviceSubscriptions:
    def test_one_row_per_device_with_its_subscriptions(self, msp_env, httpx_mock):
        _greenlake_devices(httpx_mock, SERIAL_DEVICES)

        first, renewed, unlicensed = get_device_subscriptions("ExampleUni").parsed()

        assert (first.serial, first.mac, first.name, first.model, first.device_type) == (
            "CNAA000001", "aa:bb:cc:00:00:01", "EX-AP-0-01", "AP-535", "AP"
        )
        assert first.end_time() == datetime(2026, 12, 31, 18, 30, tzinfo=UTC)
        assert first.days_remaining(NOW) == 22
        current = first.current()
        assert current is not None and current.details is not None and current.details.is_eval
        assert renewed.current() is not None and renewed.current().key == "KEY2"
        assert renewed.end_time() == datetime(2030, 1, 1, tzinfo=UTC)
        assert unlicensed.subscriptions == [] and unlicensed.end_time() is None
        assert unlicensed.days_remaining(NOW) is None and not unlicensed.is_expired(NOW)

    def test_filters_on_tenant_workspace(self, msp_env, httpx_mock):
        _greenlake_devices(httpx_mock, SERIAL_DEVICES)
        get_device_subscriptions("exampleuni")

        device_request = next(r for r in httpx_mock.get_requests() if "/devices/v1/devices" in str(r.url))
        assert device_request.url.params["filter"] == "tenantWorkspaceId eq 'aaaabbbbcccc'"

    def test_given_pool_is_not_fetched_again(self, msp_env, httpx_mock):
        _greenlake_devices(httpx_mock, SERIAL_DEVICES, with_pool=False)

        rows = get_device_subscriptions("ExampleUni", pool=POOL).parsed()

        assert not [r for r in httpx_mock.get_requests() if "/subscriptions/v1/" in str(r.url)]
        assert rows[0].current().details.sku == "Q9Y58-EVALS"

    def test_subscription_missing_from_pool_has_no_details(self, msp_env, httpx_mock):
        _greenlake_devices(httpx_mock, SERIAL_DEVICES[:1], with_pool=False)

        [row] = get_device_subscriptions("ExampleUni", pool=[]).parsed()

        assert row.current().details is None and row.current().key == "KEY1"

    def test_expired(self):
        row = DeviceSubscriptions.from_raw(
            {"device": {"serialNumber": "X"}, "subscriptions": [{"subscription": _device_sub("s", "K", "2026-01-01T00:00:00Z")}]}
        )
        assert row.is_expired(NOW) and row.days_remaining(NOW) < 0
