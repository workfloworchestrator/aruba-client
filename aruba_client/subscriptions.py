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

"""License (subscription) expiry per tenant, from the HPE GreenLake platform APIs.

In an MSP setup every subscription lives in the **MSP workspace's pool**
(``/subscriptions/v1/subscriptions``, ``management: "MSP"``). That endpoint answers the
MSP token only: a tenant token obtained by the RFC 8693 exchange is rejected with
``401 HPE_GL_DM_INVALID_ACCOUNT``. The MSP API client needs the
``ccs.subscription-management.subscription.read`` permission.

A pool entry does not say which tenant it belongs to (its ``tags`` are hand-typed free
text and often missing). The reliable link is the device inventory
(``/devices/v1/devices``, also with the MSP token): each device carries its
``tenantWorkspaceId`` and the subscription(s) it consumes, including ``endTime``. One
subscription key can be spread over the devices of several tenants.

So :func:`get_subscriptions` lists the tenant's devices (server-side filtered on
``tenantWorkspaceId``), groups their subscriptions, and enriches each with its pool entry.
:func:`get_expiring_subscriptions` narrows that to the ones ending within N days.
:func:`get_device_subscriptions` keeps the device level instead: per device (serial) the
subscriptions it consumes, so a caller can store the license end date on each AP.
"""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx
import structlog

from aruba_client._http import ArubaClientError, _request_with_retry
from aruba_client.client import _msp_token_from_config, _paginate, _resolve_workspace_id
from aruba_client.config import ArubaConfig
from aruba_client.schema import (
    CentralResponse,
    DeviceSubscriptions,
    Subscription,
    TenantSubscription,
    _as_utc,
    _dt,
)

logger = structlog.get_logger(__name__)

_FAR_FUTURE = datetime.max.replace(tzinfo=UTC)

GREENLAKE_SUBSCRIPTIONS_URL = "https://global.api.greenlake.hpe.com/subscriptions/v1/subscriptions"
GREENLAKE_DEVICES_URL = "https://global.api.greenlake.hpe.com/devices/v1/devices"
SUBSCRIPTIONS_PAGE_SIZE = 100
SUBSCRIPTIONS_PERMISSION = "ccs.subscription-management.subscription.read"
DEVICES_PERMISSION = "read access to devices (device management)"
DEVICES_PAGE_SIZE = 2000

# Device inventory pages of 2000 can be slow to serve.
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)


def _get_page(url: str, token: str, params: dict[str, Any], *, context: str, permission: str) -> dict:
    """GET one GreenLake page; raise :class:`ArubaClientError` with status and body on failure.

    ``permission`` names the GreenLake permission the endpoint needs, quoted in the 403 message.
    """
    response = _request_with_retry(
        "GET",
        url,
        context=context,
        params=params,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=_TIMEOUT,
    )
    if response.status_code == HTTPStatus.OK:
        return response.json()

    hint = ""
    if response.status_code == HTTPStatus.FORBIDDEN:
        hint = f" (does the MSP API client have {permission}?)"
    raise ArubaClientError(f"{context} failed ({response.status_code}){hint}: {response.text}")


def _fetch_all(
    url: str,
    token: str,
    *,
    page_size: int,
    context: str,
    permission: str,
    params: dict[str, Any] | None = None,
) -> list[dict]:
    """Collect every item of an offset-paginated GreenLake list endpoint."""

    def fetch(offset: int) -> dict:
        page_params = {**(params or {}), "limit": page_size, "offset": offset}
        page = _get_page(url, token, page_params, context=context, permission=permission)
        logger.debug(
            "Fetched GreenLake page", context=context, offset=offset, count=page.get("count"), total=page.get("total")
        )
        return page

    return list(_paginate(fetch, page_size=page_size, advance=lambda page, items: page.get("count") or len(items)))


def _fetch_pool(msp_token: str) -> list[dict]:
    return _fetch_all(
        GREENLAKE_SUBSCRIPTIONS_URL,
        msp_token,
        page_size=SUBSCRIPTIONS_PAGE_SIZE,
        context="GreenLake subscriptions",
        permission=SUBSCRIPTIONS_PERMISSION,
    )


def get_msp_subscriptions(*, config: ArubaConfig | None = None) -> CentralResponse[list[dict], list[Subscription]]:
    """Every subscription in the MSP pool, used or not — see :class:`~aruba_client.schema.Subscription`."""
    if config is None:
        config = ArubaConfig()

    msp_token = _msp_token_from_config(config)
    rows = _fetch_pool(msp_token)
    logger.info("Fetched MSP subscriptions", count=len(rows))
    return CentralResponse(rows, Subscription.list_from_raw)


def _fetch_tenant_devices(msp_token: str, workspace_id: str) -> list[dict]:
    """The GreenLake device inventory of one tenant workspace (server-side filtered)."""
    return _fetch_all(
        GREENLAKE_DEVICES_URL,
        msp_token,
        page_size=DEVICES_PAGE_SIZE,
        context="GreenLake devices",
        permission=DEVICES_PERMISSION,
        params={"filter": f"tenantWorkspaceId eq '{workspace_id}'"},
    )


def _group_device_subscriptions(devices: list[dict], pool: list[dict]) -> list[dict]:
    """Turn device rows into one row per subscription (see ``TenantSubscription`` for the shape)."""
    pool_by_id = {row.get("id"): row for row in pool}
    entries: dict[str, dict] = {}
    counts: dict[str, int] = defaultdict(int)
    types: dict[str, set[str]] = defaultdict(set)

    for device in devices:
        for sub in device.get("subscription") or []:
            sub_id = sub.get("id") or sub.get("key")
            if not sub_id:
                continue
            entries.setdefault(sub_id, sub)
            counts[sub_id] += 1
            if device_type := device.get("deviceType"):
                types[sub_id].add(device_type)

    rows = [
        {
            "subscription": sub,
            "deviceCount": counts[sub_id],
            "deviceTypes": sorted(types[sub_id]),
            "details": pool_by_id.get(sub.get("id")),
        }
        for sub_id, sub in entries.items()
    ]
    # Soonest-ending first, on the parsed date; rows without an end date go last.
    return sorted(rows, key=lambda row: _dt(row["subscription"], "endTime") or _FAR_FUTURE)


def get_subscriptions(
    customer_name: str, *, config: ArubaConfig | None = None
) -> CentralResponse[list[dict], list[TenantSubscription]]:
    """Subscriptions consumed by ``customer_name``'s devices, soonest-ending first.

    ``customer_name`` is matched like :func:`~aruba_client.client.get_central_client` does
    (case-insensitive GreenLake workspace name). See :class:`~aruba_client.schema.TenantSubscription`.
    """
    if config is None:
        config = ArubaConfig()

    msp_token = _msp_token_from_config(config)
    devices = _fetch_tenant_devices(msp_token, _resolve_workspace_id(msp_token, customer_name))
    rows = _group_device_subscriptions(devices, _fetch_pool(msp_token))
    logger.info("Fetched tenant subscriptions", customer=customer_name, devices=len(devices), subscriptions=len(rows))
    return CentralResponse(rows, TenantSubscription.list_from_raw)


def get_expiring_subscriptions(
    customer_name: str,
    within_days: int = 90,
    *,
    now: datetime | None = None,
    config: ArubaConfig | None = None,
) -> list[TenantSubscription]:
    """The tenant's subscriptions ending within ``within_days`` (already expired ones included), soonest first.

    A naive ``now`` is taken to be UTC.
    """
    now = _as_utc(now) if now else datetime.now(UTC)
    cutoff = now + timedelta(days=within_days)
    subscriptions = get_subscriptions(customer_name, config=config).parsed()
    return [s for s in subscriptions if s.end_time is not None and s.end_time <= cutoff]


def get_device_subscriptions(
    customer_name: str,
    *,
    pool: list[dict] | None = None,
    config: ArubaConfig | None = None,
) -> CentralResponse[list[dict], list[DeviceSubscriptions]]:
    """Every GreenLake device of ``customer_name`` with the subscriptions it consumes.

    One row per device, in inventory order; devices without a subscription are included with an
    empty list. Each subscription carries its pool entry (sku, status, eval) when available.

    ``pool`` takes the raw rows of :func:`get_msp_subscriptions` (``.raw``). A caller that walks
    all tenants fetches the pool once and passes it here; without it, this call fetches the pool
    itself. See :class:`~aruba_client.schema.DeviceSubscriptions`.
    """
    if config is None:
        config = ArubaConfig()

    msp_token = _msp_token_from_config(config)
    devices = _fetch_tenant_devices(msp_token, _resolve_workspace_id(msp_token, customer_name))
    pool_by_id = {row.get("id"): row for row in (pool if pool is not None else _fetch_pool(msp_token))}
    rows = [
        {
            "device": device,
            "subscriptions": [
                {"subscription": sub, "details": pool_by_id.get(sub.get("id"))}
                for sub in device.get("subscription") or []
            ],
        }
        for device in devices
    ]
    logger.info("Fetched tenant device subscriptions", customer=customer_name, devices=len(rows))
    return CentralResponse(rows, DeviceSubscriptions.list_from_raw)
